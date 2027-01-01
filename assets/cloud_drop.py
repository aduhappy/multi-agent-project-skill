#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""cloud_drop.py — 云端沙箱（如 Gemini Web 任务模式）与本地 Google Drive 同步目录单包投递与乐观锁合入工具（纯标准库）

设计目的：
  云端工具（如 Gemini Web 的 Google Drive 接口）无法原地覆写已有 Markdown 文件字节，若直接新建同名
  `AGENTS.md` / `STATUS.md` 会产生重复同名文件与双同步盘冲突，且长耗时云端任务直接整文件覆盖会冲掉
  本地 Agent 并发追加的交接记录。本脚本通过「云端打单包投进 `<docs_dir>/_云端投递/` → 本地预检合入（检测到基线或并发冲突即停止写盘；提交失败时尝试回滚并报告未恢复路径；单文件写入采用临时文件原子替换）」解决：

用法：
  1. 云端沙箱打包（在沙箱镜像目录内过完闸门后执行，产出唯一命名的二进制 .zip 供上传至 `_云端投递/`）：
     python scripts/cloud_drop.py pack <staged_root> -o <drop.zip_or_dir> \\
         --role reviewer --tool "Gemini Web" --model "Gemini Neon" --family "Google" \\
         --card T12 --expect-state 🟡 --new-state 🔵 \\
         --role-line "- 复核方：工具【Gemini Web】/ 模型【Gemini Neon】/ 家族【Google】/ 日期【2026-12-28】；结论【PASS】；报告【文档/T12_独立复核_Neon_2026-12-28.md】" \\
         --status-append /tmp/status_append.md \\
         --deliverable 文档/T12_独立复核_Neon_2026-12-28.md

  2. 本地查看待合入云端投递包（只读预检，不写盘）：
     python scripts/cloud_drop.py status [PATH] [--drop <zip_or_dir>] [--json]

  3. 本地预检合入（两阶段预检：检测到基线或并发冲突即停止写盘；通过后以临时文件原子替换纯追加 STATUS.md、仅改卡面进度回写、落盘交付物、联动 sync_board、将原包搬入项目 `_已合入/` 并写入 `applied_ledger.jsonl` 台账，提交失败时尝试回滚并报告未恢复路径，外部空 `YYYY-MM-DD` 目录自动清理）：
     python scripts/cloud_drop.py apply [PATH] [--drop <zip_or_dir>] [--dry-run] [--force] [--keep-zip] [--no-sync]

  4. 收口卸重清理（仅放行 `✅已收口` / `🗄️作废` 卡，默认 `--dry-run` 只读预览，显式 `--apply` 删 `_已合入/*.zip` 与关联 `_覆盖备份/<drop_id>*`，永久保留 `applied_ledger.jsonl`）：
     python scripts/cloud_drop.py purge [PATH] (--card T<N> | --closed) [--apply] [--json]

  5. 只读全局扫件（按 `--inbox` > `MAP_CLOUD_INBOX` > `handoff_config.json` 的 `cloud_inbox_dir` 定位收件箱，只读扫描全部项目待合入包）：
     python scripts/cloud_drop.py inbox [PATH] [--inbox <dir>] [--json]
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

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

MANIFEST_NAME = "drop_manifest.json"
STATUS_APPEND_NAME = "status_append.md"
FILES_PREFIX = "files/"
LEDGER_FILENAME = getattr(hl, "CLOUD_DROP_LEDGER_FILENAME", "applied_ledger.jsonl")
LEDGER_SCHEMA_VERSION = 1
LEDGER_REQUIRED_KEYS: tuple[str, ...] = (
    "schema_version",
    "drop_id",
    "applied_at",
    "card",
    "role",
    "family",
    "tool",
    "model",
    "scope_anchor",
    "archive_name",
    "deliverables",
    "source_kind",
)
BACKUP_SUBDIR = "_覆盖备份"
INBOX_ENV_VAR = "MAP_CLOUD_INBOX"
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_ZIP_MEMBERS = 500
MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024  # 256 MiB ceiling (>50MB rasters belong on local scratch)

VALID_ROLES = ("executor", "reviewer", "controller")
ROLE_ALLOWED_EXPECT_STATES: dict[str, tuple[str, ...]] = {
    "executor": ("⬜", "⏳", "⛔"),
    "reviewer": ("🟡", "🔵"),
    "controller": ("🟠", "⏸", "⬜", "⏳", "🟡", "🔵", "✅", "⛔", "🗄"),
}
ROLE_ALLOWED_NEW_STATES: dict[str, tuple[str, ...]] = {
    "executor": ("⏳", "🟡"),
    "reviewer": ("🟡", "🔵"),
    "controller": ("🟠", "⏸", "⬜", "⏳", "🟡", "🔵", "✅", "⛔", "🗄"),
}
_SAFE_DROP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ANY_LINEBREAK_RE = re.compile(r"[\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")
SUPPORTED_SCHEMA_VERSIONS: frozenset[str] = frozenset({__version__})
_GOVERNANCE_SCRIPTS_CI: frozenset[str] = frozenset({
    "scripts/handoff_lib.py",
    "scripts/check_handoff.py",
    "scripts/archive_status.py",
    "scripts/sync_board.py",
    "scripts/upgrade.py",
    "scripts/fingerprint.py",
    "scripts/cloud_drop.py",
    "scripts/readme.md",
})
_DEFAULT_STATE_WORDS: dict[str, str] = {
    "🟠": "待裁定",
    "⬜": "可派",
    "⏳": "执行中",
    "🟡": "待复核",
    "🔵": "待收口",
    "✅": "已收口",
    "⛔": "退回",
    "🗄": "作废",
    "⏸": "暂缓",
}


# =====================================================================
# Hash, Normalization & Atomic File Helpers
# =====================================================================


_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_required_hex64(val: object, field_label: str) -> tuple[Optional[str], str]:
    if not isinstance(val, str) or not val.strip():
        return None, f"{field_label} 缺失或为空（须为 64 位十六进制 SHA-256）"
    s = val.strip().lower()
    if not _HEX64_RE.fullmatch(s):
        return None, f"{field_label} 格式非法：{val!r}（须为 64 位十六进制 SHA-256）"
    return s, ""


def normalize_utf8_lf(raw_bytes: bytes) -> str:
    text = raw_bytes.decode("utf-8-sig")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def norm_sha256_text(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    return sha256_bytes(norm.encode("utf-8"))


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    hl.atomic_write_bytes(path, data)


def _encode_preserving_eol_and_bom(orig_bytes: bytes, new_text_lf: str) -> bytes:
    has_bom = orig_bytes.startswith(b"\xef\xbb\xbf")
    eol = hl.detect_eol(orig_bytes) if orig_bytes else "\n"
    norm = new_text_lf.replace("\r\n", "\n").replace("\r", "\n")
    encoded = (norm.replace("\n", "\r\n") if eol == "\r\n" else norm).encode("utf-8")
    return (b"\xef\xbb\xbf" + encoded) if has_bom else encoded


_WIN_RESERVED_DEVICE_NAMES: frozenset[str] = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})
_WIN_ILLEGAL_SEGMENT_RE = re.compile(r'[:<>"|?*\x00-\x1f]')


def _sanitize_rel_project_path(raw_rel: object) -> tuple[Optional[str], str]:
    cleaned, reason = hl._validate_rel_config_path(raw_rel)
    if cleaned is None:
        return None, reason
    parts = cleaned.split("/")
    for seg in parts:
        if seg.endswith(".") or seg != seg.strip():
            return None, f"禁止路径段末尾含点或首尾含空白（防 Windows 别名绕过）：{cleaned!r}"
        if _WIN_ILLEGAL_SEGMENT_RE.search(seg):
            return None, f"禁止路径段含 Windows 非法字符或 ADS 冒号：{cleaned!r}"
        base_stem = seg.split(".", 1)[0].casefold()
        if base_stem in _WIN_RESERVED_DEVICE_NAMES:
            return None, f"禁止路径段使用 Windows 保留设备名：{cleaned!r}"
    parts_ci = [p.casefold() for p in parts]
    if ".git" in parts_ci or "__pycache__" in parts_ci:
        return None, f"禁止写入受保护系统目录 {cleaned!r}"
    return cleaned, ""


def _is_symlink_or_junction(p: Path) -> bool:
    """Detect POSIX/Windows symlinks AND Windows NTFS directory junctions (IO_REPARSE_TAG_MOUNT_POINT) on Python 3.10+."""
    if p.is_symlink():
        return True
    try:
        st = os.lstat(p)
        tag = getattr(st, "st_reparse_tag", 0)
        if tag in (0xA0000003, 0xA000000C):
            return True
    except OSError:
        pass
    return False


def _assert_no_symlink_under_root(root: Path, rel_path: str) -> tuple[Optional[Path], str]:
    """Check every component from `root` along `rel_path` BEFORE `.resolve()` so directory aliases, junctions & symlinks escaping `root` are caught."""
    root_res = root.resolve()
    cur = root
    for part in rel_path.split("/"):
        if not part:
            continue
        cur = cur / part
        if _is_symlink_or_junction(cur):
            return None, f"安全拦截：路径含符号链接或目录联接 {cur.relative_to(root).as_posix()!r}"
    try:
        res = cur.resolve()
        res.relative_to(root_res)
    except ValueError:
        return None, f"安全拦截：路径解析后越出项目根 {rel_path!r}"
    return res, ""


def _check_real_path_permission(
    root: Path,
    rel_p: str,
    *,
    role: str,
    channel: str,
    cfg: hl.HandoffConfig,
) -> str:
    perm_err = _check_write_permission(rel_p, role=role, channel=channel, cfg=cfg)
    if perm_err:
        return perm_err
    res_fp, sym_err = _assert_no_symlink_under_root(root, rel_p)
    if res_fp is None:
        return sym_err
    real_rel = res_fp.relative_to(root.resolve()).as_posix()
    if real_rel.casefold() != rel_p.casefold():
        perm_err2 = _check_write_permission(real_rel, role=role, channel=channel, cfg=cfg)
        if perm_err2:
            return perm_err2
    return ""


def _paths_file_dir_conflict(rel_a: str, rel_b: str) -> bool:
    """Return True if one relative file path is an ancestor directory of the other (case-insensitive)."""
    a = rel_a.casefold().rstrip("/")
    b = rel_b.casefold().rstrip("/")
    return a.startswith(b + "/") or b.startswith(a + "/")


def _check_file_dir_collision_in_root_and_vfs(
    root: Path,
    rel_p: str,
    virtual_fs: Optional[dict[str, tuple[str, bytes]]],
) -> str:
    # 1. Check virtual_fs for file/directory ancestor conflicts
    if virtual_fs:
        for _, (v_rel, _) in virtual_fs.items():
            if _paths_file_dir_conflict(rel_p, v_rel):
                return f"路径文件/目录冲突：{rel_p} 与同批已计划写入的 {v_rel} 存在父子路径重叠"
    # 2. Check existing filesystem: any ancestor of rel_p is an existing regular file, or rel_p itself is a directory
    parts = rel_p.split("/")
    cur = root
    for anc in parts[:-1]:
        cur = cur / anc
        if cur.exists() and not cur.is_dir():
            return f"路径文件/目录冲突：{rel_p} 的上级路径 {cur.relative_to(root).as_posix()} 已是普通文件"
    target_fp = root / rel_p
    if target_fp.exists() and target_fp.is_dir():
        return f"路径文件/目录冲突：目标路径本地已是目录：{rel_p}"
    return ""


def _rel_ci_is_same_or_under(rel_p: str, dir_rel: str) -> bool:
    p_ci = rel_p.casefold().rstrip("/")
    d_ci = dir_rel.casefold().rstrip("/")
    return p_ci == d_ci or p_ci.startswith(d_ci + "/")


def _check_write_permission(
    rel_p: str,
    *,
    role: str,
    channel: str,
    cfg: hl.HandoffConfig,
) -> str:
    """Enforce role/channel governance boundaries case-insensitively.
    Permission violations are always INVALID and can NEVER be bypassed by --force."""
    p_ci = rel_p.casefold()
    rules_rel = f"{cfg.docs_dir}/{hl.RULES_FILENAME}"
    index_rel = cfg.index_file

    if p_ci == "status.md":
        return f"安全拦截：禁止通过 {channel} 覆写 STATUS.md（请使用 --status-append 纯追加）"
    if p_ci == rules_rel.casefold():
        return f"安全拦截：禁止通过 {channel} 覆写 {rules_rel}（请使用 upgrade.py 升级）"
    if p_ci == hl.CONFIG_FILENAME.casefold():
        return f"安全拦截：禁止通过 {channel} 创建或覆写本地工作区配置 {hl.CONFIG_FILENAME}"
    if p_ci == index_rel.casefold():
        return f"安全拦截：禁止通过 {channel} 直接覆写任务卡索引 {index_rel}（由 sync_board.py 自动同步）"
    if p_ci in _GOVERNANCE_SCRIPTS_CI:
        return f"安全拦截：禁止通过 {channel} 创建或覆写核心治理脚本/说明 {rel_p}"
    if _rel_ci_is_same_or_under(rel_p, cfg.cloud_drop_dir):
        return f"安全拦截：禁止通过 {channel} 写入云端投递箱目录 {rel_p}"
    if _rel_ci_is_same_or_under(rel_p, cfg.archived_cards_dir):
        return f"安全拦截：禁止通过 {channel} 写入归档任务卡目录 {rel_p}"

    if channel == "deliverables":
        if p_ci == "agents.md":
            return "安全拦截：AGENTS.md 为受保护入口，禁止通过 deliverables 写入（主控更新请用 --controlled-update）"
        auth_tables_ci = {
            f"{cfg.docs_dir}/关键数字.md".casefold(),
            f"{cfg.docs_dir}/对外名称对照.md".casefold(),
        }
        if p_ci in auth_tables_ci:
            return f"安全拦截：{rel_p} 为权威层表，禁止通过 deliverables 覆写（主控更新请用 --controlled-update 带基线乐观锁）"
        if role in ("executor", "reviewer") and _rel_ci_is_same_or_under(rel_p, cfg.cards_dir):
            return f"安全拦截：角色 {role} 禁止通过 deliverables 写入任务卡目录 {rel_p}（请使用 --card 参数更新进度回写）"
    elif channel == "controlled_updates":
        if role != "controller":
            return f"安全拦截：非主控角色 {role} 不允许使用 controlled_updates"
        if _rel_ci_is_same_or_under(rel_p, cfg.cards_dir):
            return f"安全拦截：禁止通过 controlled_updates 整文件覆写任务卡 {rel_p}（请使用 --card 参数更新进度回写）"
    return ""


def _normalize_state_symbol(raw_state: str) -> Optional[str]:
    if not raw_state or _ANY_LINEBREAK_RE.search(raw_state):
        return None
    m = hl.STATE_RE.search(raw_state)
    return m.group(0) if m else None


def _format_state_display(raw_state: str) -> tuple[Optional[str], str]:
    """Format state symbol + word (preserving optional single-line trailing parenthetical note)."""
    if not raw_state or _ANY_LINEBREAK_RE.search(raw_state):
        return None, ""
    sym = _normalize_state_symbol(raw_state)
    if sym is None:
        return None, ""
    disp_sym = "🗄️" if sym == "🗄" else ("⏸️" if sym == "⏸" else sym)
    m = hl.STATE_RE.search(raw_state)
    assert m is not None
    tail = raw_state[m.end() :].lstrip("\ufe0f \t*").strip()
    if tail:
        return sym, f"{disp_sym}{tail}"
    word = _DEFAULT_STATE_WORDS.get(sym, "")
    return sym, f"{disp_sym}{word}"


# =====================================================================
# Card `## 进度回写` Isolation & Surgical Patching
# =====================================================================


def _find_unique_progress_section_span(text: str) -> tuple[Optional[tuple[int, int]], str]:
    """Return ((heading_line_idx, section_end_line_idx), err) for the UNIQUE visible `## 进度回写` / `### 进度回写`."""
    doc = hl.parse_markdown(text, strip_comments=True)
    matches: list[tuple[int, int]] = []
    for idx, b in enumerate(doc.blocks):
        if b.kind == "heading" and b.level in (2, 3) and b.title.startswith("进度回写"):
            start_line = b.start_line
            start_lvl = b.level
            end_line = len(doc.lines)
            for nb in doc.blocks[idx + 1 :]:
                if nb.kind == "heading" and nb.level <= start_lvl:
                    end_line = nb.start_line
                    break
            matches.append((start_line, end_line))
    if not matches:
        return None, "任务卡缺少 `## 进度回写` 节"
    if len(matches) > 1:
        return None, f"任务卡存在 {len(matches)} 个重复的 `进度回写` 节，拒绝写入"
    return matches[0], ""


def _find_progress_section_line_span(text: str) -> Optional[tuple[int, int]]:
    span, _ = _find_unique_progress_section_span(text)
    return span


def _visible_progress_line_indices(norm_text: str, sec_s: int, sec_e: int) -> set[int]:
    """Return 0-based line indices inside [sec_s+1, sec_e) that belong to visible non-code, non-HTML-comment AST blocks."""
    doc = hl.parse_markdown(norm_text, strip_comments=True)
    vis: set[int] = set()
    for b in doc.blocks:
        if b.end_line <= sec_s or b.start_line >= sec_e:
            continue
        if b.kind in ("fenced_code", "indented_code", "html_comment", "heading"):
            continue
        for ln_idx in range(max(sec_s + 1, b.start_line), min(sec_e, b.end_line)):
            vis.add(ln_idx)
    return vis


def compute_card_locked_body_sha256(card_text: str) -> str:
    """Compute UTF-8 LF SHA-256 of everything OUTSIDE `## 进度回写` (proving 🔒 & body untouched)."""
    if card_text.startswith("\ufeff"):
        card_text = card_text[1:]
    norm = card_text.replace("\r\n", "\n").replace("\r", "\n")
    lines = norm.splitlines()
    span, _ = _find_unique_progress_section_span(norm)
    if span is None:
        outside = "\n".join(lines)
    else:
        s, e = span
        # Keep the `## 进度回写` heading line itself so heading tampering is also caught
        outside = "\n".join(lines[: s + 1] + lines[e:])
    return sha256_bytes(outside.encode("utf-8"))


_CONTROLLER_LINE_RE = re.compile(r"^(?:[-*+][ \t]+)?\*{0,2}主控收口\*{0,2}[ \t]*[:：](.*)$")


def _extract_role_row_label(line: str) -> str:
    head = re.split(r"[:：]", line.strip(), maxsplit=1)[0]
    head = re.sub(r"^[-*+][ \t]+", "", head).replace("*", "").strip()
    return head


def apply_card_progress_patch_text(
    card_text: str,
    *,
    role: str,
    new_state_raw: str,
    role_line: str,
    expect_state: Optional[str] = None,
) -> tuple[Optional[str], str]:
    """Surgically update ONLY the single visible `- 状态：...` and the role's row inside the single visible `## 进度回写`.
    Guarantees 0 byte changes outside `## 进度回写` and full AST alignment with `handoff_lib.parse_card_state`."""
    if role not in VALID_ROLES:
        return None, f"非法角色 {role!r}"
    if _ANY_LINEBREAK_RE.search(new_state_raw):
        return None, "new_state 必须为单行文本（禁止包含任意换行或 Unicode 行分隔符）"
    sym, state_disp = _format_state_display(new_state_raw)
    if sym is None:
        return None, f"无法从 new_state {new_state_raw!r} 解析合法状态图标"
    if sym not in ROLE_ALLOWED_NEW_STATES[role]:
        return None, f"角色 {role} 无权将任务卡状态改为 {state_disp}（允许：{''.join(ROLE_ALLOWED_NEW_STATES[role])}）"

    norm = card_text.replace("\r\n", "\n").replace("\r", "\n")
    if norm.startswith("\ufeff"):
        norm = norm[1:]
    trailing_nl = norm.endswith("\n")
    lines = norm.splitlines()
    span, span_err = _find_unique_progress_section_span(norm)
    if span is None:
        return None, span_err

    cur_visible_state = hl.parse_card_state(norm)
    effective_prev = expect_state or cur_visible_state
    if effective_prev and effective_prev not in ROLE_ALLOWED_EXPECT_STATES[role]:
        return (
            None,
            f"角色 {role} 无权从当前状态 {effective_prev} 修改任务卡状态（允许前置状态：{''.join(ROLE_ALLOWED_EXPECT_STATES[role])}）",
        )

    sec_s, sec_e = span
    vis_indices = _visible_progress_line_indices(norm, sec_s, sec_e)
    sec_lines = list(lines[sec_s:sec_e])

    # 1. Locate the UNIQUE visible top-level `- 状态：...` line using AST-aligned visibility
    state_line_offsets: list[int] = []
    for idx in range(1, len(sec_lines)):
        abs_idx = sec_s + idx
        if abs_idx not in vis_indices:
            continue
        ln = sec_lines[idx]
        if not ln or ln[0] in (" ", "\t", ">"):
            continue
        if hl.CARD_STATE_LINE_RE.match(ln):
            state_line_offsets.append(idx)
    if not state_line_offsets:
        return None, "任务卡 `## 进度回写` 节内未找到可见的顶格 `状态：` 行"
    if len(state_line_offsets) > 1:
        return None, f"任务卡 `## 进度回写` 节内存在 {len(state_line_offsets)} 条可见顶格 `状态：` 行，拒绝写入"

    st_off = state_line_offsets[0]
    orig_st_ln = sec_lines[st_off]
    prefix_m = re.match(r"^((?:[-*+][ \t]+)?\**状态\**[ \t]*[:：]\**)", orig_st_ln)
    prefix = prefix_m.group(1) if prefix_m else "- 状态："
    new_st_line = f"{prefix}{state_disp}" if re.search(r"[:：]\s*$", prefix) else f"- 状态：{state_disp}"
    if len(new_st_line) > 400:
        return None, f"状态行超 400 字上限（当前 {len(new_st_line)} 字，A009）"
    sec_lines[st_off] = new_st_line

    # 2. Update or insert role row (check raw linebreaks BEFORE strip so trailing U+2028/U+2029/U+0085 are rejected!)
    if role_line and _ANY_LINEBREAK_RE.search(role_line):
        return None, "role_line 必须为单行文本（禁止包含任意换行或 Unicode 行分隔符）"
    clean_role_line = role_line.strip()
    if clean_role_line:
        if not re.match(r"^[-*+][ \t]+", clean_role_line):
            clean_role_line = f"- {clean_role_line}"
        if len(clean_role_line) > 400:
            return None, f"进度回写单行超 400 字上限（当前 {len(clean_role_line)} 字，A009）"

        target_label = _extract_role_row_label(clean_role_line)
        if role == "executor":
            if not hl._EXECUTOR_LINE_RE.match(clean_role_line):
                return None, "执行方回写行须以 `- 执行方：` 开头"
            line_re = hl._EXECUTOR_LINE_RE
        elif role == "reviewer":
            if not hl._REVIEWER_LINE_RE.match(clean_role_line):
                return None, "复核方回写行须以 `- 复核方：` 或 `- 复核方（一审/二审）：` 开头"
            line_re = hl._REVIEWER_LINE_RE
        else:
            if not _CONTROLLER_LINE_RE.match(clean_role_line):
                return None, "主控回写行须以 `- 主控收口：` 开头"
            line_re = _CONTROLLER_LINE_RE

        replaced = False
        last_matching_idx: Optional[int] = None
        unfilled_matching_idx: Optional[int] = None
        for idx in range(1, len(sec_lines)):
            abs_idx = sec_s + idx
            if abs_idx not in vis_indices:
                continue
            ln = sec_lines[idx]
            if not ln or ln[0] in (" ", "\t", ">"):
                continue
            if line_re.match(ln.strip()):
                last_matching_idx = idx
                cur_lbl = _extract_role_row_label(ln)
                if cur_lbl == target_label:
                    sec_lines[idx] = clean_role_line
                    replaced = True
                    break
                if role == "reviewer" and cur_lbl == "复核方":
                    parts_c = re.split(r"[:：]", ln, maxsplit=1)
                    rest = parts_c[1] if len(parts_c) > 1 else ""
                    _, is_ph, _ = hl._check_single_role_rest(rest, "复核方")
                    if is_ph and unfilled_matching_idx is None:
                        unfilled_matching_idx = idx

        if not replaced:
            if role == "reviewer" and unfilled_matching_idx is not None:
                sec_lines[unfilled_matching_idx] = clean_role_line
            elif last_matching_idx is not None:
                if role == "reviewer":
                    sec_lines.insert(last_matching_idx + 1, clean_role_line)
                else:
                    sec_lines[last_matching_idx] = clean_role_line
            else:
                sec_lines.insert(st_off + 1, clean_role_line)

    rebuilt_lines = lines[:sec_s] + sec_lines + lines[sec_e:]
    rebuilt = "\n".join(rebuilt_lines) + ("\n" if trailing_nl else "")

    # Verify locked body invariant, unique visible progress section & unique state line after rebuild
    if compute_card_locked_body_sha256(rebuilt) != compute_card_locked_body_sha256(norm):
        return None, "内部安全校验失败：非进度回写区哈希发生变化"
    post_span, post_span_err = _find_unique_progress_section_span(rebuilt)
    if post_span is None:
        return None, f"内部安全校验失败：写入后进度回写节结构异常（{post_span_err}）"
    ps_s, ps_e = post_span
    post_lines = rebuilt.splitlines()
    post_vis = _visible_progress_line_indices(rebuilt, ps_s, ps_e)
    post_st_cnt = sum(
        1
        for i in range(ps_s + 1, ps_e)
        if i in post_vis and post_lines[i] and post_lines[i][0] not in (" ", "\t", ">") and hl.CARD_STATE_LINE_RE.match(post_lines[i])
    )
    if post_st_cnt != 1:
        return None, f"内部安全校验失败：写入后可见状态行数量异常（实测 {post_st_cnt} 条，期望 1 条）"
    if hl.parse_card_state(rebuilt) != sym:
        return None, f"内部安全校验失败：写入后重读状态为 {hl.parse_card_state(rebuilt)!r} != 目标 {sym!r}"
    if role in ("executor", "reviewer") and clean_role_line:
        id_ok, id_msg = hl.check_card_role_identity(rebuilt, role)
        if not id_ok:
            return None, f"回写行身份字段不完整（{id_msg}）"
    return rebuilt, ""


# =====================================================================
# STATUS.md Validation & Byte-Preserving Pure-Append Splice
# =====================================================================


def validate_status_append_text(
    append_text: str,
    cfg: hl.HandoffConfig,
    today: date,
) -> tuple[bool, list[str], str]:
    """Validate that `status_append.md` contains >=1 valid 4-section handoff block with ZERO unconsumed text."""
    norm = append_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if norm.startswith("\ufeff"):
        norm = norm[1:].strip()
    if not norm:
        return False, [], "status_append.md 为空"

    sdoc = hl.parse_status_document(norm)
    if any(ln.strip() for ln in sdoc.preamble):
        return (
            False,
            [],
            "status_append.md 顶部存在非交接标题内容（须直接以 `## Handoff（YYYY-MM-DD...）` 或 `### ...` 开头）",
        )
    if any(ln.strip() for ln in sdoc.postamble):
        return (
            False,
            [],
            "status_append.md 末尾存在非交接段内容（如附加二级标题或散落正文），拒绝静默丢弃",
        )
    if any(g.strip() for g in sdoc.gaps):
        return (
            False,
            [],
            "status_append.md 交接段之间存在未识别的额外节或非交接正文，拒绝静默丢弃",
        )
    if not sdoc.blocks:
        return False, [], "status_append.md 未识别出合法交接段标题（须为 ## 或 ### 且含 Handoff/交接 或日期）"

    issues: list[str] = []
    clean_blocks: list[str] = []
    tz_date_cap = today + timedelta(days=1)
    for seg in sdoc.blocks:
        seg_s = seg.strip()
        clean_blocks.append(seg_s)
        d = hl.block_latest_date(seg_s, tz_date_cap)
        if d is None:
            issues.append("交接段缺少不晚于今日（含跨时区 +1 天宽容）的有效日期")
        missing = hl.missing_handoff_sections(seg_s)
        if missing:
            issues.append("交接段缺节：" + "、".join(missing))
        if len(seg_s) > cfg.handoff_max_chars:
            issues.append(f"交接段字数 {len(seg_s)} 超上限 {cfg.handoff_max_chars} 字（A011）")
        if hl.DATE_PLACEHOLDER_RE.search(seg_s) or hl.STATUS_FIELD_PLACEHOLDER_RE.search(seg_s):
            issues.append("交接段仍含未填模板占位符")
    if issues:
        return False, [], "；".join(issues)
    return True, clean_blocks, ""


def _handoff_block_signature(seg: str) -> tuple[str, str]:
    """Return (normalized_full_block_sha, heading_title) for idempotent duplicate detection."""
    s = seg.replace("\r\n", "\n").replace("\r", "\n").strip()
    doc = hl.parse_markdown(s)
    title = doc.blocks[0].title.strip() if (doc.blocks and doc.blocks[0].kind == "heading") else s.splitlines()[0].strip()
    compact = re.sub(r"\s+", " ", s)
    return sha256_bytes(compact.encode("utf-8")), title


def _locate_status_splice_points(norm_text: str) -> tuple[Optional[int], Optional[int]]:
    """Return (first_block_start_line, last_block_content_end_line) in 0-based line coordinates.
    `last_block_content_end_line` points immediately after the last non-blank line of the last handoff block,
    strictly before any trailing `> ⚠️` postamble or trailing non-handoff section."""
    doc = hl.parse_markdown(norm_text)
    lines = list(doc.lines)
    headings: list[tuple[int, int, str]] = [
        (b.start_line, b.level, b.non_code_text().strip())
        for b in doc.blocks
        if b.kind == "heading"
    ]
    handoff_heads = [
        (i, lvl, t)
        for i, lvl, t in headings
        if lvl in (2, 3) and hl.is_handoff_heading(t) and not hl.HANDOFF_INNER_HEAD_RE.match(t)
    ]
    if not handoff_heads:
        return None, None
    handoff_starts = {i for i, _, _ in handoff_heads}
    first_start = handoff_heads[0][0]
    last_start, last_lvl, _ = handoff_heads[-1]
    next_end = next(
        (
            i
            for i, lvl, t in headings
            if i > last_start
            and (
                i in handoff_starts
                or lvl < last_lvl
                or (lvl == last_lvl and not hl.HANDOFF_INNER_HEAD_RE.match(t))
            )
        ),
        len(lines),
    )
    end_idx = next_end
    while end_idx > last_start and not lines[end_idx - 1].strip():
        end_idx -= 1
    while end_idx > last_start and re.match(r"^>\s*⚠️", lines[end_idx - 1].strip()):
        end_idx -= 1
        while end_idx > last_start and not lines[end_idx - 1].strip():
            end_idx -= 1
    return first_start, end_idx


def pure_append_status_bytes(
    existing_status_bytes: bytes,
    new_blocks: Sequence[str],
    today: date,
) -> tuple[bytes, int, int]:
    """Splice `new_blocks` into `existing_status_bytes` WITHOUT altering a single untouched byte, blank line,
    or mixed EOL in existing history, while keeping trailing `> ⚠️` postamble at bottom."""
    has_bom = existing_status_bytes.startswith(b"\xef\xbb\xbf")
    raw_no_bom = existing_status_bytes[3:] if has_bom else existing_status_bytes
    eol = hl.detect_eol(existing_status_bytes) if existing_status_bytes else "\n"
    raw_text = raw_no_bom.decode("utf-8") if raw_no_bom else ""
    norm = raw_text.replace("\r\n", "\n").replace("\r", "\n")

    if not norm.strip():
        body = f"{eol}{eol}".join(b.strip().replace("\r\n", "\n").replace("\r", "\n").replace("\n", eol) for b in new_blocks if b.strip())
        if raw_text:
            # Preserve existing whitespace-only STATUS content as leading prefix instead of discarding it
            sep = "" if (raw_text.endswith(("\n", "\r")) or not raw_text) else eol
            out = (raw_text + sep + body + eol).encode("utf-8")
        else:
            header = f"# STATUS.md — 增量 Handoff（最近一次交接）{eol}{eol}"
            out = (header + body + eol).encode("utf-8")
        return (b"\xef\xbb\xbf" + out) if has_bom else out, len([b for b in new_blocks if b.strip()]), 0

    sdoc = hl.parse_status_document(norm)
    existing_sigs = {_handoff_block_signature(b)[0] for b in sdoc.blocks}

    to_add: list[str] = []
    skipped = 0
    for b in new_blocks:
        bs = b.strip()
        if not bs:
            continue
        sig, _ = _handoff_block_signature(bs)
        if sig in existing_sigs:
            skipped += 1
            continue
        existing_sigs.add(sig)
        to_add.append(bs)

    if not to_add:
        return existing_status_bytes, 0, skipped

    rev_order = False
    if len(sdoc.blocks) >= 2:
        tz_date_cap = today + timedelta(days=1)
        d_first = hl.block_latest_date(sdoc.blocks[0], tz_date_cap)
        d_last = hl.block_latest_date(sdoc.blocks[-1], tz_date_cap)
        rev_order = bool(d_first and d_last and d_first > d_last)

    formatted_add = f"{eol}{eol}".join(
        b.replace("\r\n", "\n").replace("\r", "\n").replace("\n", eol)
        for b in (reversed(to_add) if rev_order else to_add)
    )

    orig_lines = raw_text.splitlines(keepends=True)
    first_start, last_end = _locate_status_splice_points(norm)
    if first_start is None or last_end is None:
        prefix = raw_text
        if not prefix.endswith(("\n", "\r")):
            sep = eol + eol
        elif prefix.endswith(("\n\n", "\r\n\r\n")):
            sep = ""
        else:
            sep = eol
        rebuilt_str = prefix + sep + formatted_add + eol
    elif rev_order:
        prefix = "".join(orig_lines[:first_start])
        suffix = "".join(orig_lines[first_start:])
        if prefix and not prefix.endswith(("\n", "\r")):
            lead_sep = eol + eol
        elif prefix and not prefix.endswith(("\n\n", "\r\n\r\n")):
            lead_sep = eol
        else:
            lead_sep = ""
        rebuilt_str = prefix + lead_sep + formatted_add + eol + eol + suffix
    else:
        prefix = "".join(orig_lines[:last_end])
        suffix = "".join(orig_lines[last_end:])
        if prefix and not prefix.endswith(("\n", "\r")):
            lead_sep = eol + eol
        else:
            lead_sep = eol
        if suffix:
            if suffix.strip():
                if suffix.startswith(("\r\n", "\n")):
                    rebuilt_str = prefix + lead_sep + formatted_add + eol + suffix
                else:
                    rebuilt_str = prefix + lead_sep + formatted_add + eol + eol + suffix
            else:
                # Preserve exact trailing whitespace/blank lines verbatim after the newly appended block's own EOL
                rebuilt_str = prefix + lead_sep + formatted_add + eol + suffix
        else:
            rebuilt_str = prefix + lead_sep + formatted_add + eol

    out_bytes = rebuilt_str.encode("utf-8")
    return (b"\xef\xbb\xbf" + out_bytes) if has_bom else out_bytes, len(to_add), skipped


def pure_append_status_text(
    existing_status_text: str,
    new_blocks: Sequence[str],
    today: date,
) -> tuple[str, int, int]:
    """Append `new_blocks` to `existing_status_text` without modifying any existing lines, keeping trailing `> ⚠️` postamble at bottom.
    Returns (updated_lf_text, appended_count, skipped_dup_count)."""
    norm = existing_status_text.replace("\r\n", "\n").replace("\r", "\n")
    if norm.startswith("\ufeff"):
        norm = norm[1:]
    out_b, added, skipped = pure_append_status_bytes(norm.encode("utf-8"), new_blocks, today)
    return out_b.decode("utf-8"), added, skipped


# =====================================================================
# Locate Card Helper (Strictly Restricted to Active cards_dir)
# =====================================================================


def find_card_file(
    root: Path,
    cfg: hl.HandoffConfig,
    card_arg: str,
    *,
    expected_card_id: str = "",
) -> Optional[Path]:
    """Locate an active task card strictly inside symlink-free `root / cfg.cards_dir` with matching card_id and no cid_mismatch."""
    cards_dir_res, cards_sym_err = _assert_no_symlink_under_root(root, cfg.cards_dir)
    if cards_dir_res is None or not cards_dir_res.is_dir():
        return None
    cards_dir = root / cfg.cards_dir
    target = card_arg.strip()
    if not target:
        return None

    def _is_valid_active_card(fp: Path) -> bool:
        if fp.is_symlink() or not fp.is_file():
            return False
        if fp.suffix.lower() != ".md":
            return False
        if "复核" in fp.stem or fp.name == hl.ARCHIVED_INDEX_FILENAME:
            return False
        try:
            rel_fp = fp.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return False
        res_chk, sym_chk_err = _assert_no_symlink_under_root(root, rel_fp)
        if res_chk is None or sym_chk_err:
            return False
        if os.path.normcase(str(fp.resolve().parent)) != os.path.normcase(str(cards_dir_res)):
            return False
        hdr = hl.parse_card_header(hl.read_utf8(fp), fp.stem)
        if hdr.cid_mismatch:
            return False
        if expected_card_id:
            actual_cid = (hdr.card_id or hl.extract_card_id(fp.stem)).strip()
            if actual_cid.upper() != expected_card_id.strip().upper():
                return False
        return True

    if "/" in target or "\\" in target or target.lower().endswith(".md"):
        cand_rel, _ = _sanitize_rel_project_path(target)
        if not cand_rel:
            return None
        res_cand, sym_err = _assert_no_symlink_under_root(root, cand_rel)
        if res_cand is None or sym_err:
            return None
        direct = root / cand_rel
        return direct if _is_valid_active_card(direct) else None

    cards = [fp for fp in sorted(cards_dir.glob("*.md")) if _is_valid_active_card(fp)]
    exact = [fp for fp in cards if hl.extract_card_id(fp.stem).upper() == target.upper()]
    if exact:
        return exact[0]
    by_name = [fp for fp in cards if fp.stem.upper() == target.upper() or fp.name.upper() == target.upper()]
    return by_name[0] if by_name else None


# =====================================================================
# Subcommand 1: `pack` (Cloud VM Sandbox -> `.zip` Drop Package)
# =====================================================================


def _slug_token(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "", raw.strip())
    return cleaned[:24] if cleaned else fallback


def cmd_pack(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"错误：沙箱镜像根目录不存在：{root}", file=sys.stderr)
        return 2
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    cfg = hl.load_handoff_config(root)

    role = args.role
    tool_name = (args.tool or "").strip()
    model_name = (args.model or "").strip()
    raw_family = (args.family or "").strip()
    norm_fam = hl.normalize_family_name(raw_family or model_name, custom_families=cfg.custom_families)
    if not tool_name or not model_name or not norm_fam or norm_fam == "UNKNOWN":
        print(
            f"错误：打包身份不完整或家族无法识别（tool={tool_name!r}, model={model_name!r}, family={raw_family!r} -> {norm_fam or '空'}）。",
            file=sys.stderr,
        )
        return 1

    # 1. Validate deliverables
    deliverables_meta: dict[str, dict[str, Any]] = {}
    payload_bytes_map: dict[str, bytes] = {}
    seen_payload_ci: dict[str, str] = {}
    for raw_d in args.deliverable or []:
        rel_d, err = _sanitize_rel_project_path(raw_d)
        if rel_d is None:
            print(f"错误：非法交付物相对路径 {raw_d!r}（{err}）", file=sys.stderr)
            return 1
        perm_err = _check_real_path_permission(root, rel_d, role=role, channel="deliverables", cfg=cfg)
        if perm_err:
            print(f"错误：{perm_err}", file=sys.stderr)
            return 1
        rel_ci = rel_d.casefold()
        if rel_ci in seen_payload_ci:
            print(f"错误：交付物路径重复或大小写冲突：{rel_d} vs {seen_payload_ci[rel_ci]}", file=sys.stderr)
            return 1
        for prev_rel in seen_payload_ci.values():
            if _paths_file_dir_conflict(rel_d, prev_rel):
                print(f"错误：交付物存在文件与目录父子路径冲突：{rel_d} vs {prev_rel}", file=sys.stderr)
                return 1
        src_fp = root / rel_d
        if src_fp.is_symlink() or not src_fp.is_file():
            print(f"错误：未找到有效交付物普通文件（或为符号链接）：{src_fp}", file=sys.stderr)
            return 1
        data = src_fp.read_bytes()
        deliverables_meta[rel_d] = {
            "sha256": sha256_bytes(data),
            "size": len(data),
        }
        payload_bytes_map[rel_d] = data
        seen_payload_ci[rel_ci] = rel_d

    # 2. Validate controlled_updates (controller only)
    controlled_meta: dict[str, dict[str, Any]] = {}
    for spec in args.controlled_update or []:
        if role != "controller":
            print("错误：仅主控（--role controller）允许使用 --controlled-update 更新已有治理文件。", file=sys.stderr)
            return 1
        if "=" not in spec:
            print(f"错误：--controlled-update 格式须为 <相对路径>=<原始基线文件路径>：{spec!r}", file=sys.stderr)
            return 1
        raw_rel, raw_base = spec.split("=", 1)
        rel_u, err = _sanitize_rel_project_path(raw_rel)
        if rel_u is None:
            print(f"错误：非法受控更新路径 {raw_rel!r}（{err}）", file=sys.stderr)
            return 1
        perm_err = _check_real_path_permission(root, rel_u, role=role, channel="controlled_updates", cfg=cfg)
        if perm_err:
            print(f"错误：{perm_err}", file=sys.stderr)
            return 1
        rel_ci = rel_u.casefold()
        if rel_ci in seen_payload_ci:
            print(f"错误：{rel_u} 与 {seen_payload_ci[rel_ci]} 存在路径重复或大小写冲突。", file=sys.stderr)
            return 1
        for prev_rel in seen_payload_ci.values():
            if _paths_file_dir_conflict(rel_u, prev_rel):
                print(f"错误：受控更新存在文件与目录父子路径冲突：{rel_u} vs {prev_rel}", file=sys.stderr)
                return 1
        new_fp = root / rel_u
        base_fp = Path(raw_base).expanduser().resolve()
        if new_fp.is_symlink() or not new_fp.is_file() or base_fp.is_symlink() or not base_fp.is_file():
            print(f"错误：受控更新文件或基线文件不存在（或为符号链接）：{new_fp} / {base_fp}", file=sys.stderr)
            return 1
        new_data = new_fp.read_bytes()
        base_data = base_fp.read_bytes()
        controlled_meta[rel_u] = {
            "base_raw_sha256": sha256_bytes(base_data),
            "base_norm_sha256": norm_sha256_text(normalize_utf8_lf(base_data)),
            "sha256": sha256_bytes(new_data),
            "norm_sha256": norm_sha256_text(normalize_utf8_lf(new_data)),
            "size": len(new_data),
        }
        payload_bytes_map[rel_u] = new_data
        seen_payload_ci[rel_ci] = rel_u

    # 2b. If controller delivers full card file(s) inside cfg.cards_dir, enforce cid_mismatch & full A017 on them too!
    if role == "controller":
        cards_dir_ci = cfg.cards_dir.rstrip("/").casefold()
        for rel_d in sorted(deliverables_meta.keys()):
            parent_d = rel_d.rsplit("/", 1)[0] if "/" in rel_d else ""
            fname_d = rel_d.rsplit("/", 1)[-1]
            stem_d = Path(fname_d).stem
            if parent_d.casefold() == cards_dir_ci and fname_d.lower().endswith(".md") and "复核" not in stem_d and fname_d != hl.ARCHIVED_INDEX_FILENAME:
                try:
                    ctext = normalize_utf8_lf(payload_bytes_map[rel_d])
                except UnicodeDecodeError:
                    print(f"错误：交付的任务卡 {rel_d} 不是合法 UTF-8 文本", file=sys.stderr)
                    return 1
                chdr = hl.parse_card_header(ctext, stem_d)
                if chdr.cid_mismatch:
                    print(f"错误：交付的任务卡 {rel_d} 文件名卡号与一级标题卡号不一致", file=sys.stderr)
                    return 1
                ccid = (chdr.card_id or hl.extract_card_id(stem_d)).strip()
                cst = hl.parse_card_state(ctext) or ""
                c_a017 = _validate_role_a017_on_patched_card(
                    ctext,
                    hdr=chdr,
                    role="controller",
                    card_id=ccid,
                    project_root=root,
                    cfg=cfg,
                    overlay_files=payload_bytes_map,
                    new_state_sym=cst,
                )
                if c_a017:
                    print(f"错误：{c_a017}", file=sys.stderr)
                    return 1

    # 3. Validate card_patch (optional)
    card_patch_obj: Optional[dict[str, Any]] = None
    card_slug = "CTRL"
    if args.card:
        card_fp = find_card_file(root, cfg, args.card)
        if card_fp is None:
            print(f"错误：在 {root / cfg.cards_dir} 下未找到有效在用任务卡 {args.card!r}", file=sys.stderr)
            return 1
        card_rel = card_fp.relative_to(root).as_posix()
        if card_rel.casefold() in seen_payload_ci:
            print(f"错误：任务卡 {card_rel} 不能同时出现在交付物/受控更新与 --card 中。", file=sys.stderr)
            return 1
        hdr = hl.parse_card_header(hl.read_utf8(card_fp), card_fp.stem)
        cid = (hdr.card_id or hl.extract_card_id(card_fp.stem)).strip()
        card_slug = _slug_token(cid, "CARD")

        if args.base_card:
            base_card_fp = Path(args.base_card).expanduser().resolve()
            if not base_card_fp.is_file():
                print(f"错误：--base-card 文件不存在：{base_card_fp}", file=sys.stderr)
                return 1
            base_card_text = normalize_utf8_lf(base_card_fp.read_bytes())
            edited_card_text = normalize_utf8_lf(card_fp.read_bytes())
            if compute_card_locked_body_sha256(base_card_text) != compute_card_locked_body_sha256(edited_card_text):
                print(
                    "错误：检测到任务卡 `## 进度回写` 以外的正文或 🔒 节被修改！执行方/复核方严禁改动非进度回写区。",
                    file=sys.stderr,
                )
                return 1
            base_state = hl.parse_card_state(base_card_text)
            _, new_state_disp = hl.parse_card_state_label(edited_card_text)
            expect_st = _normalize_state_symbol(args.expect_state) if args.expect_state else base_state
            new_st_raw = args.new_state if args.new_state else new_state_disp
            role_ln = args.role_line or ""
            if not role_ln:
                base_rows_set = {s for _, _, s in hl.extract_card_progress_rows(base_card_text)}
                fallback_ln = ""
                for _, _, s_row in hl.extract_card_progress_rows(edited_card_text):
                    matched_role = (
                        (role == "executor" and bool(hl._EXECUTOR_LINE_RE.match(s_row)))
                        or (role == "reviewer" and bool(hl._REVIEWER_LINE_RE.match(s_row)))
                        or (role == "controller" and bool(_CONTROLLER_LINE_RE.match(s_row)))
                    )
                    if matched_role:
                        fallback_ln = s_row
                        if s_row not in base_rows_set:
                            role_ln = s_row
                if not role_ln:
                    role_ln = fallback_ln
        else:
            base_card_text = normalize_utf8_lf(card_fp.read_bytes())
            base_state = hl.parse_card_state(base_card_text)
            expect_st = _normalize_state_symbol(args.expect_state) if args.expect_state else base_state
            new_st_raw = args.new_state or ""
            role_ln = args.role_line or ""

        if not expect_st:
            print(f"错误：无法确定任务卡 {cid} 的期望前置状态（请传 --expect-state）。", file=sys.stderr)
            return 1
        if not new_st_raw:
            print(f"错误：指定 --card {cid} 时必须传 --new-state（或传已改好进度回写的 --base-card）。", file=sys.stderr)
            return 1
        if role in ("executor", "reviewer") and not role_ln.strip():
            print(f"错误：角色 {role} 更新任务卡 {cid} 时必须提供 --role-line 回写身份与结果。", file=sys.stderr)
            return 1

        # Dry-run patch validation against base_card_text right now
        patched_preview, p_err = apply_card_progress_patch_text(
            base_card_text,
            role=role,
            new_state_raw=new_st_raw,
            role_line=role_ln,
            expect_state=expect_st,
        )
        if patched_preview is None:
            print(f"错误：任务卡进度回写预检未通过：{p_err}", file=sys.stderr)
            return 1

        new_st_sym, new_st_disp = _format_state_display(new_st_raw)
        # Unified A017 & member-snapshot validation (checks executor, reviewer, and controller closeout identically)
        a017_err = _validate_role_a017_on_patched_card(
            patched_preview,
            hdr=hdr,
            role=role,
            card_id=cid,
            project_root=root,
            cfg=cfg,
            overlay_files=payload_bytes_map,
            new_state_sym=new_st_sym or "",
        )
        if a017_err:
            print(f"错误：{a017_err}", file=sys.stderr)
            return 1

        norm_role_ln = role_ln.strip()
        if norm_role_ln and not re.match(r"^[-*+][ \t]+", norm_role_ln):
            norm_role_ln = f"- {norm_role_ln}"
        card_patch_obj = {
            "card_id": cid,
            "card_rel_path": card_rel,
            "expect_state": expect_st,
            "new_state": new_st_disp,
            "role_line": norm_role_ln,
            "base_norm_sha256": norm_sha256_text(base_card_text),
            "locked_body_norm_sha256": compute_card_locked_body_sha256(base_card_text),
        }

    # 4. Validate status_append.md (optional but strongly recommended)
    status_append_bytes: Optional[bytes] = None
    status_append_sha: str = ""
    if args.status_append:
        sa_fp = Path(args.status_append).expanduser().resolve()
        if not sa_fp.is_file():
            print(f"错误：--status-append 文件不存在：{sa_fp}", file=sys.stderr)
            return 1
        sa_text = normalize_utf8_lf(sa_fp.read_bytes())
        sa_ok, clean_blocks, sa_err = validate_status_append_text(sa_text, cfg, today)
        if not sa_ok:
            print(f"错误：status_append 校验未通过：{sa_err}", file=sys.stderr)
            return 1
        canonical_sa = "\n\n".join(clean_blocks) + "\n"
        status_append_bytes = canonical_sa.encode("utf-8")
        status_append_sha = sha256_bytes(status_append_bytes)

    if not deliverables_meta and not controlled_meta and card_patch_obj is None and status_append_bytes is None:
        print("错误：空投递包（未包含任何交付物、任务卡更新或 STATUS 交接段），取消打包。", file=sys.stderr)
        return 1

    agents_fp = root / "AGENTS.md"
    scope_anchor = ""
    if agents_fp.is_file():
        scope_anchor, anchor_issues = hl.extract_scope_anchor_detailed(hl.read_utf8(agents_fp))
        if anchor_issues:
            print(f"错误：{'；'.join(anchor_issues)}", file=sys.stderr)
            return 1

    now_utc = datetime.now(timezone.utc)
    ts_compact = now_utc.strftime("%Y%m%d_%H%M%S")
    fam_slug = _slug_token(norm_fam, "Agent")
    uniq_tok = secrets.token_hex(3)
    drop_id = f"drop_{ts_compact}_{uniq_tok}_{card_slug}_{role}_{fam_slug}"

    manifest: dict[str, Any] = {
        "tool": "multi-agent-project/cloud_drop",
        "schema_version": __version__,
        "drop_id": drop_id,
        "created_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scope_anchor": scope_anchor,
        "actor": {
            "tool": tool_name,
            "model": model_name,
            "family": norm_fam,
            "role": role,
        },
        "note": (args.note or "").strip(),
        "has_status_append": status_append_bytes is not None,
        "status_append_sha256": status_append_sha,
        "card_patch": card_patch_obj,
        "deliverables": deliverables_meta,
        "controlled_updates": controlled_meta,
    }

    out_target = Path(args.output).expanduser().resolve()
    if out_target.is_dir() or str(args.output).endswith(("/", "\\")) or out_target.suffix.lower() != ".zip":
        out_zip = out_target / f"{drop_id}.zip"
    else:
        out_zip = out_target
    out_zip.parent.mkdir(parents=True, exist_ok=True)

    # Exclusive atomic creation (O_CREAT | O_EXCL) prevents TOCTOU overwrite if another writer creates out_zip concurrently
    try:
        excl_fd = os.open(str(out_zip), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        print(f"错误：输出文件已存在，拒绝静默覆盖：{out_zip}", file=sys.stderr)
        return 1
    try:
        with os.fdopen(excl_fd, "wb") as raw_fh:
            with zipfile.ZipFile(raw_fh, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
                if status_append_bytes is not None:
                    zf.writestr(STATUS_APPEND_NAME, status_append_bytes)
                for rel_p in sorted(payload_bytes_map.keys()):
                    zf.writestr(f"{FILES_PREFIX}{rel_p}", payload_bytes_map[rel_p])
    except BaseException:
        try:
            out_zip.unlink()
        except OSError:
            pass
        raise

    print(
        f"已生成云端投递包：{out_zip}（drop_id={drop_id}，交付物 {len(deliverables_meta)} 个，"
        f"受控更新 {len(controlled_meta)} 个，卡面更新={'是' if card_patch_obj else '否'}，"
        f"STATUS追加={'是' if status_append_bytes else '否'}）"
    )
    return 0


def _check_cross_family_on_card(
    card_text: str,
    hdr: hl.CardHeaderInfo,
    cfg: hl.HandoffConfig,
) -> tuple[bool, bool, str, bool]:
    try:
        import check_handoff as ch

        return ch.classify_card_a017_detailed(card_text, hdr)
    except ImportError:
        rev_req = (hdr.review_requirement or "").strip()
        art = (hdr.artifact_type or "").strip()
        if rev_req == "跨家族" or art in ("头条数字", "论文结论"):
            return True, True, art or "复核要求:跨家族", True
        if rev_req == "独立" or art in ("分析建模", "参数选定"):
            return True, False, art or "复核要求:独立", True
        return False, False, "", False


def _extract_card_snapshot_rel_path(card_text: str) -> tuple[bool, str, Optional[str], str]:
    """Check if 执行方 row declares 成员快照; return (has_decl, raw_path, sanitized_rel_path, err_msg)."""
    role_rest = hl._extract_progress_role_rest(card_text, "executor")
    if not role_rest or not hl._SNAPSHOT_KEY_PRESENT_RE.search(role_rest):
        return False, "", None, ""
    m = hl._SNAPSHOT_FIELD_RE.search(role_rest)
    raw_path = ""
    if m is not None:
        raw_path = next((g.strip() for g in m.groups() if g is not None), "").strip()
    raw_path = raw_path.strip("`'\" \t")
    if raw_path.lower() in ("无", "none", "-", "—", "--", "n/a"):
        return False, "", None, ""
    if not raw_path or hl.PLACEHOLDER_RE.search(raw_path):
        return True, raw_path, None, "成员快照路径为空或未填"
    clean_rel, err = _sanitize_rel_project_path(raw_path)
    if clean_rel is None:
        return True, raw_path, None, f"成员快照路径非法（{err}）：{raw_path}"
    return True, raw_path, clean_rel, ""


def _validate_role_a017_on_patched_card(
    patched_text: str,
    *,
    hdr: hl.CardHeaderInfo,
    role: str,
    card_id: str,
    project_root: Path,
    cfg: hl.HandoffConfig,
    overlay_files: Optional[dict[str, bytes]] = None,
    new_state_sym: str = "",
) -> str:
    """Enforce A017 family / member-snapshot rules identically across `pack`, `inspect_drop_package`, and `check_handoff`.
    Checks snapshot errors & under-reporting for ALL roles, and runs full closeout A017 when controller sets `✅`."""
    in_scope, need_cross, type_lbl, is_struct = _check_cross_family_on_card(patched_text, hdr, cfg)
    disp_type = type_lbl or "任务卡"
    effective_state = new_state_sym or (hl.parse_card_state(patched_text) or "")
    exec_fams = hl.extract_card_role_families(patched_text, "executor", custom_families=cfg.custom_families)
    effective_exec_fams = set(exec_fams)

    # Check header integrity on closeout (matches check_handoff.py A017)
    if role == "controller" and effective_state == "✅":
        if hdr.duplicate_fields:
            return f"任务卡 {card_id} 卡头重复声明受控字段（{'、'.join(hdr.duplicate_fields)}），A017 硬阻断"
        if hdr.review_requirement and hdr.review_requirement not in hl.VALID_REVIEW_REQUIREMENTS:
            return f"任务卡 {card_id} 复核要求「{hdr.review_requirement}」不在受控枚举内，A017 硬阻断"

    has_snap_decl, snap_raw, snap_rel, snap_path_err = _extract_card_snapshot_rel_path(patched_text)
    if has_snap_decl and snap_path_err:
        return f"任务卡 {card_id}（{disp_type}）成员快照校验失败：{snap_path_err}（A017 硬阻断）"

    overlay_ci = {k.casefold(): v for k, v in (overlay_files or {}).items()}
    if has_snap_decl and snap_rel and snap_rel.casefold() in overlay_ci:
        with tempfile.TemporaryDirectory(prefix="cloud_drop_snap_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            tmp_snap_fp = tmp_root / snap_rel
            tmp_snap_fp.parent.mkdir(parents=True, exist_ok=True)
            tmp_snap_fp.write_bytes(overlay_ci[snap_rel.casefold()])
            norm_for_snap = patched_text.replace(snap_raw, snap_rel) if snap_raw else patched_text
            snap = hl.parse_member_snapshot_families(norm_for_snap, tmp_root, custom_families=cfg.custom_families)
    else:
        snap = hl.parse_member_snapshot_families(patched_text, project_root, custom_families=cfg.custom_families)

    if snap.has_snapshot:
        if snap.errors:
            err_joined = "；".join(snap.errors)
            order_hint = (
                "（若成员快照在同批次另一投递包中，请与卡面同包打包或确保快照包文件名排在卡面包之前）"
                if any(k in err_joined for k in ("不存在", "未找到"))
                else ""
            )
            return f"任务卡 {card_id}（{disp_type}）成员快照校验失败：{err_joined}{order_hint}（A017 硬阻断）"
        if "UNKNOWN" in exec_fams:
            return f"任务卡 {card_id}（{disp_type}）执行方家族含 UNKNOWN（成员快照卡不允许 UNKNOWN），A017 硬阻断"
        effective_exec_fams |= snap.evidence_fams
        valid_ev = snap.evidence_fams - {"UNKNOWN"}
        missing_fams = valid_ev - exec_fams
        if missing_fams:
            return (
                f"任务卡 {card_id}（{disp_type}）执行方家族漏报成员快照家族"
                f"（漏报：{'+'.join(sorted(missing_fams))}），A017 硬阻断"
            )

    if role == "executor":
        if "UNKNOWN" in effective_exec_fams:
            return f"任务卡 {card_id}（{disp_type}）执行方或成员快照家族含 UNKNOWN，A017 硬阻断"
        return ""

    # Reviewer or Controller closing a card (`✅`)
    is_controller_close = (role == "controller" and effective_state == "✅")
    if role != "reviewer" and not is_controller_close:
        return ""

    rev_fams = hl.extract_card_role_families(patched_text, "reviewer", custom_families=cfg.custom_families)
    if role == "reviewer" and (not rev_fams or "UNKNOWN" in rev_fams):
        return f"任务卡 {card_id}（{disp_type}）复核方家族为空或含 UNKNOWN，A017 硬阻断"

    if in_scope and is_struct:
        if "UNKNOWN" in rev_fams:
            return f"任务卡 {card_id}（{disp_type}）复核方家族含 UNKNOWN，A017 硬阻断"
        inc_rows = hl.find_incomplete_reviewer_rows(patched_text, custom_families=cfg.custom_families)
        if inc_rows and need_cross:
            return (
                f"任务卡 {card_id}（{disp_type}）多行复核存在已填但家族为空的行"
                f"（{'、'.join(inc_rows)}），无法核验跨家族复核（A017 硬阻断）"
            )
        if "UNKNOWN" in effective_exec_fams:
            return f"任务卡 {card_id}（{disp_type}）执行方或成员快照家族含 UNKNOWN，A017 硬阻断"
        if need_cross:
            valid_exec = effective_exec_fams - {"UNKNOWN"}
            valid_rev = rev_fams - {"UNKNOWN"}
            if not valid_exec:
                return f"任务卡 {card_id}（{disp_type}）执行方家族为空，无法核验跨家族复核（A017 硬阻断）"
            if not valid_rev:
                return f"任务卡 {card_id}（{disp_type}）复核方家族为空，无法核验跨家族复核（A017 硬阻断）"
            overlap = valid_exec & valid_rev
            if overlap:
                return (
                    f"任务卡 {card_id}（{disp_type}）要求跨模型家族独立复核，"
                    f"但复核方与执行方家族重叠（{'+'.join(sorted(overlap))}），A017 硬阻断！"
                )
    return ""


# =====================================================================
# Pre-Flight Inspection & Transactional Apply Engine
# =====================================================================


@dataclass
class DropInspection:
    zip_path: Path
    drop_id: str
    created_at: str
    role: str
    actor_summary: str
    card_id: str
    note: str
    status: str  # "READY" | "ALREADY_APPLIED" | "CONFLICT" | "INVALID"
    errors: list[str]
    actions: list[str]
    deliverable_writes: list[tuple[str, bytes, bool]]  # (rel_path, data, needs_backup)
    controlled_writes: list[tuple[str, bytes, bool]]  # (rel_path, data, needs_backup)
    card_write: Optional[tuple[Path, str, bytes, bool]]  # (card_fp, rel_path, new_bytes, needs_backup)
    status_write: Optional[bytes]
    status_new_blocks: list[str] = field(default_factory=list)
    expected_pre_sha: dict[str, Optional[str]] = field(default_factory=dict)  # rel_path -> pre-commit raw sha256 or None
    actor_tool: str = ""
    actor_model: str = ""
    actor_family: str = ""
    scope_anchor: str = ""
    deliverable_paths: list[str] = field(default_factory=list)
    controlled_update_paths: list[str] = field(default_factory=list)


# =====================================================================
# Project Applied Ledger (`applied_ledger.jsonl`) & Safe Cross-Drive Move
# =====================================================================


def _strict_json_loads(raw_text: str) -> Any:
    """Parse JSON strictly: reject duplicate object keys and non-finite numeric constants (NaN/Infinity)."""

    def _no_dup_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"存在重复 JSON 键 {k!r}")
            out[k] = v
        return out

    def _reject_const(tok: str) -> Any:
        raise ValueError(f"禁止非有限数值常量 {tok!r}")

    return json.loads(raw_text, object_pairs_hook=_no_dup_pairs, parse_constant=_reject_const)


def _is_valid_date_dir_name(name: str) -> bool:
    if not _DATE_DIR_RE.fullmatch(name):
        return False
    try:
        datetime.strptime(name, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _safe_move_file(src: Path, dst: Path) -> None:
    """Move a regular file safely, supporting cross-device moves (e.g. different Windows drives) without half-written targets."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(src, dst)
        return
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, errno.EACCES, errno.EPERM):
            # Fallback to cross-device copy on Windows winerror 17 (ERROR_NOT_SAME_DEVICE) as well
            if getattr(exc, "winerror", None) != 17:
                raise
    fd, tmp_name = tempfile.mkstemp(dir=str(dst.parent), prefix=f".{dst.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out_fh, open(src, "rb") as in_fh:
            shutil.copyfileobj(in_fh, out_fh, length=1024 * 1024)
        os.replace(tmp_name, dst)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    src.unlink()


def validate_ledger_entry(obj: object) -> tuple[Optional[dict[str, Any]], str]:
    if not isinstance(obj, dict):
        return None, "台账记录须为 JSON 对象"
    missing = [k for k in LEDGER_REQUIRED_KEYS if k not in obj]
    if missing:
        return None, f"缺少必填键：{', '.join(missing)}"
    sv = obj.get("schema_version")
    if type(sv) is not int or sv != LEDGER_SCHEMA_VERSION:
        return None, f"schema_version 须为整数 {LEDGER_SCHEMA_VERSION}（实测 {sv!r}）"
    did = obj.get("drop_id")
    if not isinstance(did, str) or not _SAFE_DROP_ID_RE.fullmatch(did) or ".." in did:
        return None, f"drop_id 非法：{did!r}"
    for req_nonempty in ("applied_at", "family", "tool", "model", "source_kind"):
        v = obj.get(req_nonempty)
        if not isinstance(v, str) or not v.strip() or _ANY_LINEBREAK_RE.search(v):
            return None, f"字段 {req_nonempty} 须为非空单行字符串"
    role = obj.get("role")
    if not isinstance(role, str) or role not in VALID_ROLES:
        return None, f"字段 role 非法：{role!r}"
    for req_str in ("card", "scope_anchor", "archive_name"):
        v = obj.get(req_str)
        if not isinstance(v, str) or _ANY_LINEBREAK_RE.search(v):
            return None, f"字段 {req_str} 须为单行字符串"
    delivs = obj.get("deliverables")
    if not isinstance(delivs, list) or any(
        not isinstance(d, str) or not d.strip() or _ANY_LINEBREAK_RE.search(d) for d in delivs
    ):
        return None, "字段 deliverables 须为非空单行字符串列表"
    return obj, ""


def load_applied_ledger(
    root: Path,
    cfg: hl.HandoffConfig,
) -> tuple[Optional[list[dict[str, Any]]], dict[str, dict[str, Any]], str]:
    """Read and strictly validate `<root>/<cfg.cloud_drop_dir>/applied_ledger.jsonl`.
    Missing ledger returns ([], {}, '') for legacy compatibility; any symlink/junction, BOM,
    corrupted JSON, missing/invalid fields, or duplicate drop_id fails closed."""
    _, drop_sym_err = _assert_no_symlink_under_root(root, cfg.cloud_drop_dir)
    if drop_sym_err:
        return None, {}, drop_sym_err
    ledger_rel = f"{cfg.cloud_drop_dir}/{LEDGER_FILENAME}"
    ledger_res, led_sym_err = _assert_no_symlink_under_root(root, ledger_rel)
    if ledger_res is None:
        return None, {}, led_sym_err
    ledger_fp = root / ledger_rel
    if not ledger_fp.exists():
        return [], {}, ""
    if not ledger_fp.is_file():
        return None, {}, f"台账路径不是普通文件：{ledger_rel}"
    try:
        raw = ledger_fp.read_bytes()
    except OSError as exc:
        return None, {}, f"无法读取台账 {ledger_rel}：{exc}"
    if raw.startswith(b"\xef\xbb\xbf"):
        return None, {}, f"台账 {ledger_rel} 包含非法 UTF-8 BOM（须为 UTF-8 无 BOM + LF）"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, {}, f"台账 {ledger_rel} 不是合法 UTF-8 文本：{exc}"

    entries: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for lineno, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = _strict_json_loads(line)
        except (ValueError, json.JSONDecodeError) as exc:
            return None, {}, f"台账 {ledger_rel} 第 {lineno} 行 JSON 损坏：{exc}"
        valid_obj, v_err = validate_ledger_entry(obj)
        if valid_obj is None:
            return None, {}, f"台账 {ledger_rel} 第 {lineno} 行不合规：{v_err}"
        did = valid_obj["drop_id"]
        if did in by_id:
            return None, {}, f"台账 {ledger_rel} 第 {lineno} 行存在重复 drop_id：{did}"
        by_id[did] = valid_obj
        entries.append(valid_obj)
    return entries, by_id, ""


def serialize_ledger_entries(entries: Sequence[dict[str, Any]]) -> bytes:
    """Serialize validated ledger entries into UTF-8 (no BOM) + LF compact JSONL bytes."""
    lines: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        valid_obj, v_err = validate_ledger_entry(entry)
        if valid_obj is None:
            raise RuntimeError(f"内部台账序列化校验失败：{v_err}")
        did = valid_obj["drop_id"]
        if did in seen:
            raise RuntimeError(f"内部台账序列化校验失败：重复 drop_id={did}")
        seen.add(did)
        lines.append(json.dumps(valid_obj, ensure_ascii=False, separators=(",", ":")))
    if not lines:
        return b""
    return ("\n".join(lines) + "\n").encode("utf-8")


def _build_ledger_entry(
    *,
    drop_id: str,
    applied_at: str,
    card: str,
    role: str,
    family: str,
    tool: str,
    model: str,
    scope_anchor: str,
    archive_name: str,
    deliverables: Sequence[str],
    source_kind: str,
    backfilled: bool = False,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "schema_version": LEDGER_SCHEMA_VERSION,
        "drop_id": drop_id,
        "applied_at": applied_at,
        "card": card,
        "role": role,
        "family": family,
        "tool": tool,
        "model": model,
        "scope_anchor": scope_anchor,
        "archive_name": archive_name,
        "deliverables": list(deliverables),
        "source_kind": source_kind,
    }
    if backfilled:
        entry["backfilled"] = True
    valid_obj, err = validate_ledger_entry(entry)
    if valid_obj is None:
        raise RuntimeError(f"构建台账记录失败：{err}")
    return valid_obj


def _read_effective_bytes(
    root: Path,
    rel_path: str,
    virtual_fs: Optional[dict[str, tuple[str, bytes]]],
) -> Optional[bytes]:
    if virtual_fs is not None:
        hit = virtual_fs.get(rel_path.casefold())
        if hit is not None:
            return hit[1]
    fp = root / rel_path
    if fp.is_file():
        return fp.read_bytes()
    return None


def inspect_drop_package(
    zip_path: Path,
    root: Path,
    cfg: hl.HandoffConfig,
    today: date,
    *,
    force: bool = False,
    virtual_fs: Optional[dict[str, tuple[str, bytes]]] = None,
    ledger_by_id: Optional[dict[str, dict[str, Any]]] = None,
) -> DropInspection:
    errors: list[str] = []
    actions: list[str] = []
    deliverable_writes: list[tuple[str, bytes, bool]] = []
    controlled_writes: list[tuple[str, bytes, bool]] = []
    card_write: Optional[tuple[Path, str, bytes, bool]] = None
    status_write: Optional[bytes] = None
    status_new_blocks: list[str] = []
    expected_pre_sha: dict[str, Optional[str]] = {}

    def _fail(status_code: str, msg: str, **meta: str) -> DropInspection:
        return DropInspection(
            zip_path=zip_path,
            drop_id=meta.get("drop_id", zip_path.stem),
            created_at=meta.get("created_at", ""),
            role=meta.get("role", ""),
            actor_summary=meta.get("actor_summary", ""),
            card_id=meta.get("card_id", ""),
            note=meta.get("note", ""),
            status=status_code,
            errors=[msg, *errors],
            actions=actions,
            deliverable_writes=[],
            controlled_writes=[],
            card_write=None,
            status_write=None,
            status_new_blocks=[],
            expected_pre_sha={},
        )

    if not zip_path.is_file():
        return _fail("INVALID", f"投递包不存在：{zip_path}")

    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError, ValueError, RuntimeError, zlib.error) as exc:
        return _fail("INVALID", f"无法打开 ZIP 文件（{exc}）")

    try:
        with zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_MEMBERS:
                return _fail("INVALID", f"ZIP 条目数超限（{len(infos)} > {MAX_ZIP_MEMBERS}）")
            total_uncomp = 0
            member_names: set[str] = set()
            seen_member_ci: dict[str, str] = {}
            for zi in infos:
                total_uncomp += max(0, zi.file_size)
                if total_uncomp > MAX_UNCOMPRESSED_BYTES:
                    return _fail("INVALID", "ZIP 解压总大小超过 256MB 安全上限（大体积产物请走工作盘而非同步盘）")
                raw_name = zi.filename
                if not raw_name or "\x00" in raw_name:
                    return _fail("INVALID", f"安全拦截：ZIP 内含非法空名或空字节 {raw_name!r}")
                norm_name = raw_name.replace("\\", "/")
                if raw_name.startswith(("/", "\\")) or ".." in norm_name.split("/") or re.match(r"^[A-Za-z]:", raw_name):
                    return _fail("INVALID", f"安全拦截：ZIP 内含越界路径 {raw_name!r}")

                # Check POSIX file type & special permission bits (reject symlinks, FIFOs, devices, setuid/setgid/sticky)
                mode_full = zi.external_attr >> 16
                mode_type = mode_full & 0o170000
                if mode_type == 0o120000:
                    return _fail("INVALID", f"安全拦截：ZIP 内含符号链接 {raw_name!r}")
                if zi.is_dir():
                    if mode_type not in (0, 0o040000):
                        return _fail("INVALID", f"安全拦截：ZIP 目录条目含非法文件类型 {oct(mode_type)}：{raw_name!r}")
                else:
                    if mode_type not in (0, 0o100000):
                        return _fail("INVALID", f"安全拦截：ZIP 内含非普通文件类型 {oct(mode_type)}：{raw_name!r}")
                if (mode_full & 0o7000) != 0:
                    return _fail("INVALID", f"安全拦截：ZIP 条目含特殊权限位 {oct(mode_full & 0o7777)}：{raw_name!r}")

                if raw_name in member_names:
                    return _fail("INVALID", f"安全拦截：ZIP 内含重复成员 {raw_name!r}")
                ci_key = norm_name.casefold()
                if ci_key in seen_member_ci:
                    return _fail("INVALID", f"安全拦截：ZIP 内含大小写冲突成员 {raw_name!r} vs {seen_member_ci[ci_key]!r}")
                seen_member_ci[ci_key] = raw_name
                member_names.add(raw_name)

            if MANIFEST_NAME not in member_names:
                return _fail("INVALID", f"缺少 {MANIFEST_NAME}")

            try:
                manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8-sig"))
            except (UnicodeDecodeError, json.JSONDecodeError, zipfile.BadZipFile, OSError, RuntimeError) as exc:
                return _fail("INVALID", f"{MANIFEST_NAME} 解析失败：{exc}")

            if not isinstance(manifest, dict) or manifest.get("tool") != "multi-agent-project/cloud_drop":
                return _fail("INVALID", f"{MANIFEST_NAME} 非合法 cloud_drop 清单")

            schema_ver = manifest.get("schema_version")
            if not isinstance(schema_ver, str) or schema_ver.strip() not in SUPPORTED_SCHEMA_VERSIONS:
                return _fail(
                    "INVALID",
                    f"{MANIFEST_NAME} schema_version 不受支持（仅支持 {', '.join(sorted(SUPPORTED_SCHEMA_VERSIONS))}）：{schema_ver!r}",
                )

            raw_drop_id = manifest.get("drop_id")
            if (
                not isinstance(raw_drop_id, str)
                or not _SAFE_DROP_ID_RE.fullmatch(raw_drop_id)
                or ".." in raw_drop_id
            ):
                return _fail("INVALID", f"{MANIFEST_NAME} drop_id 非法（须为字母数字开头的单段安全标识且不含 '..'）：{raw_drop_id!r}")
            drop_id = raw_drop_id

            created_at = manifest.get("created_at")
            if created_at is None:
                created_at = ""
            elif not isinstance(created_at, str):
                return _fail("INVALID", f"{MANIFEST_NAME} created_at 须为字符串", drop_id=drop_id)
            note = manifest.get("note")
            if note is None:
                note = ""
            elif not isinstance(note, str):
                return _fail("INVALID", f"{MANIFEST_NAME} note 须为字符串", drop_id=drop_id)

            actor = manifest.get("actor")
            if not isinstance(actor, dict):
                return _fail("INVALID", f"{MANIFEST_NAME} actor 须为对象", drop_id=drop_id)
            role = actor.get("role")
            actor_tool = actor.get("tool")
            actor_model = actor.get("model")
            actor_family = actor.get("family")
            if (
                not isinstance(role, str)
                or not isinstance(actor_tool, str)
                or not isinstance(actor_model, str)
                or not isinstance(actor_family, str)
                or not actor_tool.strip()
                or not actor_model.strip()
                or not actor_family.strip()
            ):
                return _fail("INVALID", f"{MANIFEST_NAME} actor 缺少必填字符串字段（tool/model/family/role）", drop_id=drop_id)
            norm_actor_fam = hl.normalize_family_name(actor_family.strip(), custom_families=cfg.custom_families)
            if not norm_actor_fam or norm_actor_fam == "UNKNOWN":
                return _fail("INVALID", f"{MANIFEST_NAME} actor.family 无法识别：{actor_family!r}", drop_id=drop_id)
            actor_summary = f"{actor_tool.strip()} / {actor_model.strip()} / {norm_actor_fam}"
            meta_kw = {
                "drop_id": drop_id,
                "created_at": created_at,
                "role": role,
                "actor_summary": actor_summary,
                "card_id": "",
                "note": note,
            }

            if role not in VALID_ROLES:
                return _fail("INVALID", f"非法 actor.role={role!r}", **meta_kw)

            # Fail-closed applied ledger & drop_id anti-replay check (cannot be bypassed by --force!)
            if ledger_by_id is None:
                led_entries, led_map, led_err = load_applied_ledger(root, cfg)
                if led_entries is None:
                    return _fail("INVALID", f"台账校验失败（fail-closed）：{led_err}", **meta_kw)
            else:
                led_map = ledger_by_id
            if drop_id in led_map:
                prev_at = str(led_map[drop_id].get("applied_at") or "已合入")
                return _fail(
                    "INVALID",
                    f"安全拦截：重复 drop_id 重放（{drop_id} 已于 {prev_at} 合入台账，禁止重复合入或重放）",
                    **meta_kw,
                )

            # Scope anchor sanity check: ambiguous local anchors are NEVER silently ignored even with --force!
            drop_anchor = str(manifest.get("scope_anchor") or "").strip()
            local_agents_bytes = _read_effective_bytes(root, "AGENTS.md", virtual_fs)
            local_anchor = ""
            local_anchor_issues: list[str] = []
            if local_agents_bytes is not None:
                local_anchor, local_anchor_issues = hl.extract_scope_anchor_detailed(normalize_utf8_lf(local_agents_bytes))
            if local_anchor_issues:
                errors.extend(local_anchor_issues)
            if drop_anchor and local_anchor and drop_anchor.casefold() != local_anchor.casefold():
                if not force:
                    errors.append(
                        f"路径锚点不匹配：投递包声明为「{drop_anchor}」，当前目录入口为「{local_anchor}」（疑似投错课题或子线；确认无误可加 --force）"
                    )
                else:
                    actions.append(f"[⚠️ 强制忽略跨线路径锚点不匹配] 包={drop_anchor} vs 本地={local_anchor}")

            root_res = root.resolve()

            # Strict type validation for deliverables & controlled_updates (reject null, [], scalars)
            if "deliverables" in manifest:
                if not isinstance(manifest["deliverables"], dict):
                    return _fail("INVALID", "deliverables 字段须为对象（不能为 null/数组/标量）", **meta_kw)
                raw_delivs: dict[str, Any] = manifest["deliverables"]
            else:
                raw_delivs = {}

            if "controlled_updates" in manifest:
                if not isinstance(manifest["controlled_updates"], dict):
                    return _fail("INVALID", "controlled_updates 字段须为对象（不能为 null/数组/标量）", **meta_kw)
                raw_ctrl: dict[str, Any] = manifest["controlled_updates"]
            else:
                raw_ctrl = {}

            if raw_ctrl and role != "controller":
                return _fail("INVALID", f"安全拦截：非主控角色 {role} 不允许携带 controlled_updates", **meta_kw)

            all_idempotent = True
            has_any_operation = False
            in_zip_overlay: dict[str, bytes] = {}
            seen_target_ci: dict[str, str] = {}

            # 1. Inspect deliverables
            for raw_rel, info in sorted(raw_delivs.items()):
                has_any_operation = True
                rel_p, p_err = _sanitize_rel_project_path(raw_rel)
                if rel_p is None:
                    return _fail("INVALID", f"非法交付物路径 {raw_rel!r}（{p_err}）", **meta_kw)
                perm_err = _check_real_path_permission(root, rel_p, role=role, channel="deliverables", cfg=cfg)
                if perm_err:
                    return _fail("INVALID", perm_err, **meta_kw)
                rel_ci = rel_p.casefold()
                if rel_ci in seen_target_ci:
                    return _fail("INVALID", f"安全拦截：交付物目标路径重复或大小写冲突 {rel_p} vs {seen_target_ci[rel_ci]}", **meta_kw)
                for prev_label in seen_target_ci.values():
                    prev_r = prev_label.split(":", 1)[1]
                    if _paths_file_dir_conflict(rel_p, prev_r):
                        return _fail("INVALID", f"安全拦截：包内交付物存在文件/目录父子路径冲突 {rel_p} vs {prev_r}", **meta_kw)
                seen_target_ci[rel_ci] = f"deliverables:{rel_p}"

                dst_fp = (root / rel_p).resolve()
                try:
                    dst_fp.relative_to(root_res)
                except ValueError:
                    return _fail("INVALID", f"安全拦截：目标路径越出项目根 {rel_p}", **meta_kw)

                if not isinstance(info, dict):
                    return _fail("INVALID", f"交付物 {rel_p} 清单条目须为对象", **meta_kw)
                exp_sha, sha_err = _parse_required_hex64(info.get("sha256"), f"交付物 {rel_p} 的 sha256")
                if exp_sha is None:
                    return _fail("INVALID", sha_err, **meta_kw)
                zip_entry = f"{FILES_PREFIX}{rel_p}"
                if zip_entry not in member_names:
                    return _fail("INVALID", f"ZIP 内缺少交付物实体 {zip_entry}", **meta_kw)
                data = zf.read(zip_entry)
                act_sha = sha256_bytes(data)
                if act_sha != exp_sha:
                    return _fail("INVALID", f"交付物哈希校验失败 {rel_p}（期望 {exp_sha[:12]} != 实测 {act_sha[:12]}）", **meta_kw)
                in_zip_overlay[rel_p] = data

                fd_err = _check_file_dir_collision_in_root_and_vfs(root, rel_p, virtual_fs)
                if fd_err:
                    errors.append(fd_err)
                    continue
                cur_bytes = _read_effective_bytes(root, rel_p, virtual_fs)
                if cur_bytes is not None:
                    same_bytes = sha256_bytes(cur_bytes) == act_sha
                    if not same_bytes and dst_fp.suffix.lower() in (".md", ".txt", ".csv", ".py", ".json", ".yaml", ".yml"):
                        try:
                            same_bytes = norm_sha256_text(normalize_utf8_lf(cur_bytes)) == norm_sha256_text(normalize_utf8_lf(data))
                        except UnicodeDecodeError:
                            same_bytes = False
                    if same_bytes:
                        actions.append(f"[已存在且一致，跳过] {rel_p}")
                        continue
                    if not force:
                        errors.append(f"目标文件已存在且内容不同：{rel_p}（防覆盖拦截；确认覆盖可加 --force，原件将自动备份）")
                        continue
                    all_idempotent = False
                    expected_pre_sha[rel_p] = sha256_bytes(cur_bytes)
                    deliverable_writes.append((rel_p, data, True))
                    actions.append(f"[强制覆盖并备份原件] {rel_p}（{len(data)}B）")
                else:
                    all_idempotent = False
                    expected_pre_sha[rel_p] = None
                    deliverable_writes.append((rel_p, data, False))
                    actions.append(f"[新建交付物] {rel_p}（{len(data)}B）")

            # 2. Inspect controlled_updates
            for raw_rel, info in sorted(raw_ctrl.items()):
                has_any_operation = True
                rel_u, p_err = _sanitize_rel_project_path(raw_rel)
                if rel_u is None:
                    return _fail("INVALID", f"非法受控更新路径 {raw_rel!r}（{p_err}）", **meta_kw)
                perm_err = _check_real_path_permission(root, rel_u, role=role, channel="controlled_updates", cfg=cfg)
                if perm_err:
                    return _fail("INVALID", perm_err, **meta_kw)
                rel_ci = rel_u.casefold()
                if rel_ci in seen_target_ci:
                    return _fail("INVALID", f"安全拦截：受控更新目标冲突 {rel_u} vs {seen_target_ci[rel_ci]}", **meta_kw)
                for prev_label in seen_target_ci.values():
                    prev_r = prev_label.split(":", 1)[1]
                    if _paths_file_dir_conflict(rel_u, prev_r):
                        return _fail("INVALID", f"安全拦截：受控更新存在文件/目录父子路径冲突 {rel_u} vs {prev_r}", **meta_kw)
                seen_target_ci[rel_ci] = f"controlled_updates:{rel_u}"

                dst_fp = (root / rel_u).resolve()
                try:
                    dst_fp.relative_to(root_res)
                except ValueError:
                    return _fail("INVALID", f"安全拦截：受控更新越出项目根 {rel_u}", **meta_kw)

                if not isinstance(info, dict):
                    return _fail("INVALID", f"受控更新 {rel_u} 清单条目须为对象", **meta_kw)
                exp_sha, sha_err = _parse_required_hex64(info.get("sha256"), f"受控更新 {rel_u} 的 sha256")
                if exp_sha is None:
                    return _fail("INVALID", sha_err, **meta_kw)
                base_norm_sha, b_err = _parse_required_hex64(info.get("base_norm_sha256"), f"受控更新 {rel_u} 的 base_norm_sha256")
                if base_norm_sha is None:
                    return _fail("INVALID", b_err, **meta_kw)
                zip_entry = f"{FILES_PREFIX}{rel_u}"
                if zip_entry not in member_names:
                    return _fail("INVALID", f"ZIP 内缺少受控更新实体 {zip_entry}", **meta_kw)
                new_data = zf.read(zip_entry)
                if sha256_bytes(new_data) != exp_sha:
                    return _fail("INVALID", f"受控更新哈希损坏 {rel_u}", **meta_kw)
                in_zip_overlay[rel_u] = new_data
                new_text_lf = normalize_utf8_lf(new_data)
                new_norm_sha = norm_sha256_text(new_text_lf)

                fd_err = _check_file_dir_collision_in_root_and_vfs(root, rel_u, virtual_fs)
                if fd_err:
                    errors.append(fd_err)
                    continue
                local_bytes = _read_effective_bytes(root, rel_u, virtual_fs)
                if local_bytes is None:
                    errors.append(f"受控更新目标文件在本地不存在：{rel_u}")
                    continue
                local_norm_sha = norm_sha256_text(normalize_utf8_lf(local_bytes))
                if local_norm_sha == new_norm_sha:
                    actions.append(f"[受控更新已生效，跳过] {rel_u}")
                    continue
                if base_norm_sha and local_norm_sha != base_norm_sha and not force:
                    errors.append(
                        f"并发修改冲突：{rel_u} 本地内容在云端执行期间已改变（基线 {base_norm_sha[:12]} != 本地 {local_norm_sha[:12]}）"
                    )
                    continue
                all_idempotent = False
                expected_pre_sha[rel_u] = sha256_bytes(local_bytes)
                out_bytes = _encode_preserving_eol_and_bom(local_bytes, new_text_lf)
                controlled_writes.append((rel_u, out_bytes, local_norm_sha != base_norm_sha))
                actions.append(f"[受控更新] {rel_u}")

            # Build unified overlay merging prior batch virtual_fs + current drop in_zip_overlay
            effective_overlay: dict[str, bytes] = {}
            if virtual_fs:
                for _, (v_rel, v_data) in virtual_fs.items():
                    effective_overlay[v_rel] = v_data
            effective_overlay.update(in_zip_overlay)

            # 2b. Validate any full card files delivered by controller inside cfg.cards_dir against cid_mismatch & full A017!
            if role == "controller":
                cards_dir_ci = cfg.cards_dir.rstrip("/").casefold()
                for rel_d in sorted(in_zip_overlay.keys()):
                    parent_d = rel_d.rsplit("/", 1)[0] if "/" in rel_d else ""
                    fname_d = rel_d.rsplit("/", 1)[-1]
                    stem_d = Path(fname_d).stem
                    if parent_d.casefold() == cards_dir_ci and fname_d.lower().endswith(".md") and "复核" not in stem_d and fname_d != hl.ARCHIVED_INDEX_FILENAME:
                        ctext = normalize_utf8_lf(in_zip_overlay[rel_d])
                        chdr = hl.parse_card_header(ctext, stem_d)
                        if chdr.cid_mismatch:
                            return _fail("INVALID", f"安全拦截：交付的任务卡 {rel_d} 文件名卡号与一级标题卡号不一致", **meta_kw)
                        ccid = (chdr.card_id or hl.extract_card_id(stem_d)).strip()
                        cst = hl.parse_card_state(ctext) or ""
                        c_a017 = _validate_role_a017_on_patched_card(
                            ctext,
                            hdr=chdr,
                            role="controller",
                            card_id=ccid,
                            project_root=root,
                            cfg=cfg,
                            overlay_files=effective_overlay,
                            new_state_sym=cst,
                        )
                        if c_a017:
                            return _fail("INVALID", c_a017, **meta_kw)

            # 3. Inspect card_patch
            cp = manifest.get("card_patch")
            card_id = ""
            if cp is not None:
                has_any_operation = True
                if not isinstance(cp, dict):
                    return _fail("INVALID", "card_patch 须为对象", **meta_kw)
                card_id = str(cp.get("card_id") or "").strip()
                if not card_id:
                    return _fail("INVALID", "card_patch.card_id 缺失或为空", **meta_kw)
                meta_kw["card_id"] = card_id
                card_rel_hint = str(cp.get("card_rel_path") or "").strip()
                if card_rel_hint:
                    clean_card_hint, hint_err = _sanitize_rel_project_path(card_rel_hint)
                    if clean_card_hint is None:
                        return _fail("INVALID", f"card_patch.card_rel_path 非法：{card_rel_hint!r}（{hint_err}）", **meta_kw)
                    _, hint_sym_err = _assert_no_symlink_under_root(root, clean_card_hint)
                    if hint_sym_err:
                        return _fail("INVALID", hint_sym_err, **meta_kw)
                    hint_parent = clean_card_hint.rsplit("/", 1)[0] if "/" in clean_card_hint else ""
                    if hint_parent.casefold() != cfg.cards_dir.rstrip("/").casefold() or not clean_card_hint.lower().endswith(".md"):
                        return _fail(
                            "INVALID",
                            f"安全拦截：card_patch 目标 {clean_card_hint!r} 不在活跃任务卡目录 {cfg.cards_dir!r} 内",
                            **meta_kw,
                        )
                    card_rel_hint = clean_card_hint

                expect_st_raw = str(cp.get("expect_state") or "")
                expect_st = _normalize_state_symbol(expect_st_raw) or ""
                new_st_raw = str(cp.get("new_state") or "")
                if _ANY_LINEBREAK_RE.search(new_st_raw):
                    return _fail("INVALID", "card_patch.new_state 禁止包含任意换行或 Unicode 行分隔符", **meta_kw)
                new_st_sym = _normalize_state_symbol(new_st_raw)
                if new_st_sym is None:
                    return _fail("INVALID", f"card_patch.new_state 非法：{new_st_raw!r}", **meta_kw)
                if new_st_sym not in ROLE_ALLOWED_NEW_STATES[role]:
                    return _fail("INVALID", f"安全拦截：角色 {role} 无权将任务卡状态改为 {new_st_raw!r}", **meta_kw)
                if expect_st and expect_st not in ROLE_ALLOWED_EXPECT_STATES[role]:
                    return _fail("INVALID", f"安全拦截：角色 {role} 无权从前置状态 {expect_st} 修改任务卡", **meta_kw)

                raw_role_ln = str(cp.get("role_line") or "")
                if _ANY_LINEBREAK_RE.search(raw_role_ln):
                    return _fail("INVALID", "card_patch.role_line 禁止包含任意换行或 Unicode 行分隔符", **meta_kw)
                role_ln = raw_role_ln.strip()
                if role in ("executor", "reviewer") and not role_ln:
                    return _fail("INVALID", f"安全拦截：角色 {role} 更新任务卡必须提供非空 role_line", **meta_kw)
                locked_sha, l_err = _parse_required_hex64(cp.get("locked_body_norm_sha256"), "card_patch.locked_body_norm_sha256")
                if locked_sha is None:
                    return _fail("INVALID", l_err, **meta_kw)
                base_c_sha, bc_err = _parse_required_hex64(cp.get("base_norm_sha256"), "card_patch.base_norm_sha256")
                if base_c_sha is None:
                    return _fail("INVALID", bc_err, **meta_kw)

                _, cards_dir_sym_err = _assert_no_symlink_under_root(root, cfg.cards_dir)
                if cards_dir_sym_err:
                    return _fail("INVALID", cards_dir_sym_err, **meta_kw)

                card_fp = find_card_file(root, cfg, card_rel_hint or card_id, expected_card_id=card_id)
                if card_fp is None:
                    if card_rel_hint and (root / card_rel_hint).is_file():
                        return _fail(
                            "INVALID",
                            f"安全拦截：目标文件 {card_rel_hint} 不是合法在用任务卡（或卡号/标题卡号不一致）",
                            **meta_kw,
                        )
                    errors.append(f"未找到目标在用任务卡：{card_rel_hint or card_id}（须位于 {cfg.cards_dir}/ 且卡号为 {card_id}）")
                else:
                    actual_card_rel = card_fp.relative_to(root).as_posix()
                    if actual_card_rel.casefold() in seen_target_ci:
                        return _fail("INVALID", f"安全拦截：任务卡 {actual_card_rel} 与 {seen_target_ci[actual_card_rel.casefold()]} 目标冲突", **meta_kw)
                    seen_target_ci[actual_card_rel.casefold()] = f"card_patch:{actual_card_rel}"

                    local_card_bytes = _read_effective_bytes(root, actual_card_rel, virtual_fs)
                    assert local_card_bytes is not None
                    local_card_lf = normalize_utf8_lf(local_card_bytes)
                    cur_st = hl.parse_card_state(local_card_lf)
                    cur_locked_sha = compute_card_locked_body_sha256(local_card_lf)
                    cur_full_norm_sha = norm_sha256_text(local_card_lf)

                    already_has_line = (not role_ln) or any(
                        s_row == role_ln or s_row == f"- {role_ln}"
                        for _, _, s_row in hl.extract_card_progress_rows(local_card_lf)
                    )
                    progressed_states = {
                        "⏳": ("⏳", "🟡", "🔵", "✅"),
                        "🟡": ("🟡", "🔵", "✅"),
                        "🔵": ("🔵", "✅"),
                    }.get(new_st_sym or "", (new_st_sym,))
                    is_already_merged = (
                        (cur_st == new_st_sym and already_has_line)
                        or (bool(role_ln) and already_has_line and cur_st in progressed_states and (not locked_sha or cur_locked_sha == locked_sha))
                    )
                    if is_already_merged:
                        hdr_local = hl.parse_card_header(local_card_lf, card_fp.stem)
                        cid_local = (hdr_local.card_id or hl.extract_card_id(card_fp.stem)).strip()
                        a017_err = _validate_role_a017_on_patched_card(
                            local_card_lf,
                            hdr=hdr_local,
                            role=role,
                            card_id=cid_local,
                            project_root=root,
                            cfg=cfg,
                            overlay_files=effective_overlay,
                            new_state_sym=cur_st or "",
                        )
                        if a017_err:
                            return _fail("INVALID", a017_err, **meta_kw)
                        actions.append(f"[任务卡进度已合入，跳过] {actual_card_rel}（状态 {cur_st}）")
                    else:
                        if cur_st and cur_st not in ROLE_ALLOWED_EXPECT_STATES[role]:
                            return _fail(
                                "INVALID",
                                f"安全拦截：角色 {role} 无权从本地当前状态 {cur_st} 修改任务卡 {actual_card_rel}",
                                **meta_kw,
                            )
                        card_conflicts: list[str] = []
                        if locked_sha and cur_locked_sha != locked_sha:
                            card_conflicts.append(
                                f"任务卡正文冲突：{actual_card_rel} 的非进度回写区（正文或 🔒 节）在云端执行期间已被本地修改"
                            )
                        if expect_st and cur_st != expect_st:
                            card_conflicts.append(
                                f"任务卡状态冲突：{actual_card_rel} 期望前置状态 {expect_st}，本地当前为 {cur_st or '未知'}（防止多端重复派单覆盖）"
                            )
                        if base_c_sha and cur_full_norm_sha != base_c_sha and not card_conflicts:
                            card_conflicts.append(
                                f"任务卡进度回写并发冲突：{actual_card_rel} 的进度回写行在云端执行期间已被本地修改（防并发丢写或合入过期复核；确认覆盖可加 --force，原卡将自动备份）"
                            )

                        if card_conflicts and not force:
                            errors.extend(card_conflicts)
                        else:
                            card_needs_bak = bool(card_conflicts)
                            patched_lf, p_err = apply_card_progress_patch_text(
                                local_card_lf,
                                role=role,
                                new_state_raw=new_st_raw,
                                role_line=role_ln,
                                expect_state=cur_st or expect_st,
                            )
                            if patched_lf is None:
                                return _fail("INVALID", f"任务卡 {actual_card_rel} 回写失败：{p_err}", **meta_kw)
                            hdr_local = hl.parse_card_header(patched_lf, card_fp.stem)
                            cid_local = (hdr_local.card_id or hl.extract_card_id(card_fp.stem)).strip()
                            a017_err = _validate_role_a017_on_patched_card(
                                patched_lf,
                                hdr=hdr_local,
                                role=role,
                                card_id=cid_local,
                                project_root=root,
                                cfg=cfg,
                                overlay_files=effective_overlay,
                                new_state_sym=new_st_sym,
                            )
                            if a017_err:
                                return _fail("INVALID", a017_err, **meta_kw)
                            all_idempotent = False
                            expected_pre_sha[actual_card_rel] = sha256_bytes(local_card_bytes)
                            card_out_bytes = _encode_preserving_eol_and_bom(local_card_bytes, patched_lf)
                            card_write = (card_fp, actual_card_rel, card_out_bytes, card_needs_bak)
                            bak_note = "（强制覆盖并备份原卡）" if card_needs_bak else ""
                            actions.append(f"[更新任务卡进度回写{bak_note}] {actual_card_rel}：{cur_st} → {new_st_raw}")

            # 4. Inspect status_append.md & check 1-to-1 ZIP file bijection
            raw_has_sa = manifest.get("has_status_append")
            if not isinstance(raw_has_sa, bool):
                return _fail("INVALID", "清单 has_status_append 须为布尔值", **meta_kw)
            decl_has_sa = raw_has_sa
            zip_has_sa = STATUS_APPEND_NAME in member_names
            if decl_has_sa != zip_has_sa:
                return _fail("INVALID", f"清单 has_status_append={decl_has_sa} 与 ZIP 内 {STATUS_APPEND_NAME} 存在性不一致", **meta_kw)
            expected_zip_files = {MANIFEST_NAME}
            if zip_has_sa:
                expected_zip_files.add(STATUS_APPEND_NAME)
            for k_rel in (*raw_delivs.keys(), *raw_ctrl.keys()):
                clean_k, _ = _sanitize_rel_project_path(k_rel)
                if clean_k:
                    expected_zip_files.add(f"{FILES_PREFIX}{clean_k}")
            actual_zip_files = {n for n in member_names if not n.endswith("/")}
            extra_zip_files = sorted(actual_zip_files - expected_zip_files)
            if extra_zip_files:
                return _fail("INVALID", f"安全拦截：ZIP 内含未在清单声明的文件 {extra_zip_files[0]!r}", **meta_kw)

            if zip_has_sa:
                has_any_operation = True
                exp_sa_sha, sa_sha_err = _parse_required_hex64(manifest.get("status_append_sha256"), "status_append_sha256")
                if exp_sa_sha is None:
                    return _fail("INVALID", sa_sha_err, **meta_kw)
                sa_raw = zf.read(STATUS_APPEND_NAME)
                if sha256_bytes(sa_raw) != exp_sa_sha:
                    return _fail("INVALID", "status_append.md 哈希校验失败", **meta_kw)
                sa_ok, clean_blocks, sa_err = validate_status_append_text(normalize_utf8_lf(sa_raw), cfg, today)
                if not sa_ok:
                    return _fail("INVALID", f"status_append.md 格式不合规：{sa_err}", **meta_kw)

                local_status_bytes = _read_effective_bytes(root, "STATUS.md", virtual_fs) or b""
                merged_status_bytes, added_cnt, skipped_cnt = pure_append_status_bytes(local_status_bytes, clean_blocks, today)
                if added_cnt == 0:
                    actions.append(f"[STATUS 交接段已存在，跳过重复追加]（{skipped_cnt} 段）")
                else:
                    all_idempotent = False
                    status_write = merged_status_bytes
                    status_new_blocks = list(clean_blocks)
                    actions.append(f"[纯追加 STATUS.md] 新增 {added_cnt} 段交接" + (f"（跳过已存在 {skipped_cnt} 段）" if skipped_cnt else ""))

            if not has_any_operation:
                return _fail("INVALID", "投递包未包含任何可执行操作", **meta_kw)

            # Even without card_patch (or when card_patch skipped), if overlay writes a snapshot referenced by ANY
            # closed active card (union of disk cards AND newly added/updated batch cards in effective_overlay), re-validate A017!
            if in_zip_overlay:
                overlay_ci_keys = {k.casefold() for k in in_zip_overlay}
                cards_dir_ci = cfg.cards_dir.rstrip("/").casefold()
                candidate_cards: dict[str, tuple[str, bytes]] = {}
                cards_dir_p = root / cfg.cards_dir
                if cards_dir_p.is_dir() and not _is_symlink_or_junction(cards_dir_p):
                    for cfp in sorted(cards_dir_p.glob("*.md")):
                        if _is_symlink_or_junction(cfp) or not cfp.is_file() or "复核" in cfp.stem or cfp.name == hl.ARCHIVED_INDEX_FILENAME:
                            continue
                        crel = cfp.relative_to(root).as_posix()
                        cbytes = _read_effective_bytes(root, crel, virtual_fs)
                        if cbytes is not None:
                            candidate_cards[crel.casefold()] = (crel, cbytes)
                for o_rel, o_bytes in sorted(effective_overlay.items()):
                    o_parent = o_rel.rsplit("/", 1)[0] if "/" in o_rel else ""
                    o_fname = o_rel.rsplit("/", 1)[-1]
                    o_stem = Path(o_fname).stem
                    if o_parent.casefold() == cards_dir_ci and o_fname.lower().endswith(".md") and "复核" not in o_stem and o_fname != hl.ARCHIVED_INDEX_FILENAME:
                        candidate_cards[o_rel.casefold()] = (o_rel, o_bytes)

                for _, (crel, cbytes) in sorted(candidate_cards.items()):
                    clft = normalize_utf8_lf(cbytes)
                    cst = hl.parse_card_state(clft)
                    if cst != "✅":
                        continue
                    has_sd, _, srel, _ = _extract_card_snapshot_rel_path(clft)
                    if has_sd and srel and srel.casefold() in overlay_ci_keys:
                        cstem = Path(crel).stem
                        chdr = hl.parse_card_header(clft, cstem)
                        ccid = (chdr.card_id or hl.extract_card_id(cstem)).strip()
                        sa_err = _validate_role_a017_on_patched_card(
                            clft,
                            hdr=chdr,
                            role="controller",
                            card_id=ccid,
                            project_root=root,
                            cfg=cfg,
                            overlay_files=effective_overlay,
                            new_state_sym="✅",
                        )
                        if sa_err:
                            return _fail("INVALID", sa_err, **meta_kw)
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError, ValueError, RuntimeError, KeyError, zlib.error) as exc:
        return _fail("INVALID", f"读取投递包内容时发生错误（{type(exc).__name__}: {exc}）")

    if errors:
        status_str = "CONFLICT"
    elif all_idempotent:
        status_str = "ALREADY_APPLIED"
    else:
        status_str = "READY"

    clean_deliv_paths: list[str] = []
    for k_d in sorted(raw_delivs.keys()):
        cd_p, _ = _sanitize_rel_project_path(k_d)
        if cd_p:
            clean_deliv_paths.append(cd_p)
    clean_ctrl_paths: list[str] = []
    for k_u in sorted(raw_ctrl.keys()):
        cu_p, _ = _sanitize_rel_project_path(k_u)
        if cu_p:
            clean_ctrl_paths.append(cu_p)

    return DropInspection(
        zip_path=zip_path,
        drop_id=drop_id,
        created_at=created_at,
        role=role,
        actor_summary=actor_summary,
        card_id=card_id,
        note=note,
        status=status_str,
        errors=errors,
        actions=actions,
        deliverable_writes=deliverable_writes,
        controlled_writes=controlled_writes,
        card_write=card_write,
        status_write=status_write,
        status_new_blocks=status_new_blocks,
        expected_pre_sha=expected_pre_sha,
        actor_tool=actor_tool.strip(),
        actor_model=actor_model.strip(),
        actor_family=norm_actor_fam,
        scope_anchor=drop_anchor or local_anchor,
        deliverable_paths=clean_deliv_paths,
        controlled_update_paths=clean_ctrl_paths,
    )


def _discover_multi_lines(root: Path) -> Optional[tuple[list[tuple[str, Path]], list[str]]]:
    try:
        import upgrade as ug
    except ImportError:
        print("错误：未找到 upgrade.py，无法使用 --all-lines 解析多线根索引。", file=sys.stderr)
        return None
    is_idx, found_lines, missing_lines = ug.discover_root_index_lines(root)
    if not is_idx:
        print(f"错误：{root / 'AGENTS.md'} 不是多线课题根索引（Scope: index），无法使用 --all-lines。", file=sys.stderr)
        return None
    return found_lines, missing_lines


def _resolve_drop_targets(
    root: Path,
    cfg: hl.HandoffConfig,
    drop_args: Sequence[str],
) -> tuple[Optional[list[tuple[Path, str, Optional[Path]]]], str]:
    """Resolve one or more --drop arguments (individual .zip files or external/project drop directories).
    Returns ([(zip_path, archive_mode, external_dir_raw_or_None), ...], err_msg), where archive_mode is one of:
    'project_drop', 'external_dir', 'external_file'."""
    proj_drop_norm = os.path.normcase(str((root / cfg.cloud_drop_dir).resolve()))
    results: list[tuple[Path, str, Optional[Path]]] = []
    seen_norm: set[str] = set()
    for raw_item in drop_args:
        raw_s = (raw_item or "").strip()
        if not raw_s:
            return None, "存在空的 --drop 参数"
        dp = Path(raw_s).expanduser()
        cand = dp if dp.is_absolute() else (root / dp)
        if not cand.exists() and not cand.is_symlink():
            cand2 = root / cfg.cloud_drop_dir / raw_s
            if cand2.exists() or cand2.is_symlink():
                cand = cand2
        if not cand.exists() and not cand.is_symlink():
            return None, f"未找到指定的投递包或目录：{raw_item}"
        if _is_symlink_or_junction(cand):
            return None, f"安全拦截：拒绝符号链接或目录联接投递目标：{cand}"
        cand_res = cand.resolve()
        if cand_res.is_dir():
            cand_norm = os.path.normcase(str(cand_res))
            mode = "project_drop" if cand_norm == proj_drop_norm else "external_dir"
            ext_dir_ref = cand if mode == "external_dir" else None
            for zp in sorted(cand_res.glob("*.zip"), key=lambda p: p.name):
                if _is_symlink_or_junction(zp):
                    return None, f"安全拦截：投递目录内含符号链接包：{zp}"
                if not zp.is_file():
                    continue
                zp_res = zp.resolve()
                zp_norm = os.path.normcase(str(zp_res))
                if zp_norm not in seen_norm:
                    seen_norm.add(zp_norm)
                    results.append((zp_res, mode, ext_dir_ref))
        elif cand_res.is_file():
            parent_norm = os.path.normcase(str(cand_res.parent))
            mode = "project_drop" if parent_norm == proj_drop_norm else "external_file"
            zp_norm = os.path.normcase(str(cand_res))
            if zp_norm not in seen_norm:
                seen_norm.add(zp_norm)
                results.append((cand_res, mode, None))
        else:
            return None, f"指定的 --drop 既不是普通文件也不是目录：{raw_item}"
    return results, ""


def _inspect_line_status_data(
    line_root: Path,
    today: date,
    drop_targets: Optional[Sequence[Path]] = None,
    source_label: Optional[str] = None,
) -> tuple[hl.HandoffConfig, list[DropInspection], list[Path], bool, dict[str, Any]]:
    cfg = hl.load_handoff_config(line_root)
    for w in cfg.warnings:
        print(f"提示：{w}", file=sys.stderr)
    ledger_entries, ledger_by_id, ledger_err = load_applied_ledger(line_root, cfg)
    if drop_targets is None:
        pending = hl.list_pending_cloud_drops(line_root, cfg)
        applied = hl.list_applied_cloud_drops(line_root, cfg)
        label = cfg.cloud_drop_dir
    else:
        pending = list(drop_targets)
        applied = hl.list_applied_cloud_drops(line_root, cfg)
        label = source_label or cfg.cloud_drop_dir
    virtual_fs: dict[str, tuple[str, bytes]] = {}
    batch_ledger_view = dict(ledger_by_id) if ledger_entries is not None else None
    inspections: list[DropInspection] = []
    for fp in pending:
        ins = inspect_drop_package(
            fp,
            line_root,
            cfg,
            today,
            force=False,
            virtual_fs=virtual_fs,
            ledger_by_id=batch_ledger_view,
        )
        inspections.append(ins)
        if ins.status == "READY":
            _apply_inspection_to_virtual_fs(ins, virtual_fs)
            if batch_ledger_view is not None:
                batch_ledger_view[ins.drop_id] = {"applied_at": "同批前序包"}
    has_conflict = bool(ledger_err) or any(ins.status in ("CONFLICT", "INVALID") or bool(ins.errors) for ins in inspections)
    payload: dict[str, Any] = {
        "cloud_drop_dir": label,
        "pending_count": len(inspections),
        "applied_count": len(applied),
        "ledger_count": len(ledger_entries) if ledger_entries is not None else 0,
        "ledger_error": ledger_err,
        "has_conflict": has_conflict,
        "pending": [
            {
                "file": ins.zip_path.name,
                "drop_id": ins.drop_id,
                "created_at": ins.created_at,
                "card_id": ins.card_id,
                "role": ins.role,
                "actor": ins.actor_summary,
                "status": ins.status,
                "note": ins.note,
                "actions": ins.actions,
                "errors": ins.errors,
            }
            for ins in inspections
        ],
    }
    return cfg, inspections, applied, has_conflict, payload


def _apply_inspection_to_virtual_fs(
    ins: DropInspection,
    virtual_fs: dict[str, tuple[str, bytes]],
) -> None:
    for rel_p, data, _ in ins.deliverable_writes:
        virtual_fs[rel_p.casefold()] = (rel_p, data)
    for rel_u, data, _ in ins.controlled_writes:
        virtual_fs[rel_u.casefold()] = (rel_u, data)
    if ins.card_write is not None:
        _, card_rel, card_bytes, _ = ins.card_write
        virtual_fs[card_rel.casefold()] = (card_rel, card_bytes)
    if ins.status_write is not None:
        virtual_fs["status.md"] = ("STATUS.md", ins.status_write)


def _print_line_status_human(
    cfg: hl.HandoffConfig,
    inspections: list[DropInspection],
    applied: list[Path],
    *,
    source_label: Optional[str] = None,
    ledger_count: int = 0,
    ledger_error: str = "",
) -> None:
    label = source_label or f"{cfg.cloud_drop_dir}/"
    print(f"=== 云端投递箱状态 | 目录：{label}（待合入 {len(inspections)} 个，已合入原包 {len(applied)} 个，台账记录 {ledger_count} 条） ===")
    if ledger_error:
        print(f"❌ 台账异常（fail-closed）：{ledger_error}", file=sys.stderr)
    if not inspections:
        print("当前无待合入的云端投递包。")
        return
    for ins in inspections:
        badge = {"READY": "✅ READY", "ALREADY_APPLIED": "⏭️ 已生效", "CONFLICT": "⚠️ CONFLICT", "INVALID": "❌ INVALID"}.get(
            ins.status, ins.status
        )
        card_tag = f"[{ins.card_id}] " if ins.card_id else ""
        print(f"- {badge} `{ins.zip_path.name}` — {card_tag}{ins.role}（{ins.actor_summary}）")
        if ins.note:
            print(f"    摘要：{ins.note}")
        for act in ins.actions:
            print(f"    · {act}")
        for err in ins.errors:
            print(f"    ! {err}")


def cmd_status(args: argparse.Namespace) -> int:
    root = Path(args.path).expanduser().resolve()
    if not root.is_dir():
        print(f"错误：项目根不是目录：{root}", file=sys.stderr)
        return 2
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    drop_args = getattr(args, "drop", None) or []
    if getattr(args, "all_lines", False):
        if drop_args:
            print("错误：--all-lines 与 --drop 不能同时指定。", file=sys.stderr)
            return 2
        disc = _discover_multi_lines(root)
        if disc is None:
            return 2
        lines, missing_lines = disc
        any_conflict = bool(missing_lines) or (len(lines) == 0)
        line_reports: list[dict[str, Any]] = []
        for rel_dir, line_dir in lines:
            cfg, inspections, applied, has_conflict, payload = _inspect_line_status_data(line_dir, today)
            if has_conflict:
                any_conflict = True
            if args.json:
                line_reports.append({"line": rel_dir, **payload})
            else:
                print(f"\n>>> [{rel_dir}]")
                _print_line_status_human(
                    cfg,
                    inspections,
                    applied,
                    ledger_count=payload.get("ledger_count", 0),
                    ledger_error=payload.get("ledger_error", ""),
                )
        if not args.json:
            if missing_lines:
                print("\n⚠️ 根索引中以下子线目录缺失（未扫描）：" + "、".join(missing_lines), file=sys.stderr)
            if not lines:
                print("\n⚠️ 根索引未发现任何存在的有效子线目录。", file=sys.stderr)
        if args.json:
            agg_payload = {
                "mode": "all_lines",
                "line_count": len(line_reports),
                "missing_lines": list(missing_lines),
                "total_pending_count": sum(r["pending_count"] for r in line_reports),
                "total_applied_count": sum(r["applied_count"] for r in line_reports),
                "has_conflict": any_conflict,
                "lines": line_reports,
            }
            sys.stdout.write(json.dumps(agg_payload, ensure_ascii=False, indent=2) + "\n")
        return 1 if any_conflict else 0

    if drop_args:
        cfg_pre = hl.load_handoff_config(root)
        resolved, res_err = _resolve_drop_targets(root, cfg_pre, drop_args)
        if resolved is None:
            print(f"错误：{res_err}", file=sys.stderr)
            return 2
        src_label = "、".join(drop_args)
        cfg, inspections, applied, has_conflict, payload = _inspect_line_status_data(
            root, today, drop_targets=[zp for zp, _, _ in resolved], source_label=src_label
        )
        if args.json:
            sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            return 1 if has_conflict else 0
        _print_line_status_human(
            cfg,
            inspections,
            applied,
            source_label=src_label,
            ledger_count=payload.get("ledger_count", 0),
            ledger_error=payload.get("ledger_error", ""),
        )
        return 1 if has_conflict else 0

    cfg, inspections, applied, has_conflict, payload = _inspect_line_status_data(root, today)
    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return 1 if has_conflict else 0
    _print_line_status_human(
        cfg,
        inspections,
        applied,
        ledger_count=payload.get("ledger_count", 0),
        ledger_error=payload.get("ledger_error", ""),
    )
    return 1 if has_conflict else 0


def _move_to_applied(
    root: Path,
    cfg: hl.HandoffConfig,
    zip_path: Path,
    applied_dir: Path,
    created_dirs: Optional[list[Path]] = None,
    on_before_move: Optional[Callable[[Path, Path], None]] = None,
) -> Optional[Path]:
    """Move an applied ZIP (internal or external) into `<root>/<cfg.cloud_drop_dir>/_已合入/` safely."""
    if _is_symlink_or_junction(zip_path):
        raise RuntimeError(f"安全拦截：投递包为符号链接/目录联接，拒绝搬移：{zip_path}")
    _, drop_sym_err = _assert_no_symlink_under_root(root, cfg.cloud_drop_dir)
    if drop_sym_err:
        raise RuntimeError(drop_sym_err)
    applied_rel = f"{cfg.cloud_drop_dir}/{hl.CLOUD_DROP_APPLIED_SUBDIR}"
    applied_res, app_sym_err = _assert_no_symlink_under_root(root, applied_rel)
    if applied_res is None:
        raise RuntimeError(app_sym_err)
    if os.path.normcase(str(zip_path.resolve().parent)) == os.path.normcase(str(applied_res)):
        return None
    if created_dirs is not None:
        for cand_d in (root / cfg.cloud_drop_dir, applied_dir):
            if not cand_d.exists() and cand_d not in created_dirs:
                created_dirs.append(cand_d)
    applied_dir.mkdir(parents=True, exist_ok=True)
    dst = applied_dir / zip_path.name
    if dst.exists():
        ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        dst = applied_dir / f"{zip_path.stem}_{ts}_{secrets.token_hex(2)}.zip"
    if on_before_move is not None:
        on_before_move(zip_path, dst)
    _safe_move_file(zip_path, dst)
    return dst


def _maybe_cleanup_external_date_dir(ext_dir: Path, root: Path) -> tuple[bool, str]:
    """Safely remove an empty YYYY-MM-DD external inbox date directory after moving its ZIPs into the project.
    Never removes symlinks/junctions, filesystem roots, project root/ancestors/subtrees, non-date dirs, non-empty dirs,
    or the parent `<project>` directory."""
    if not ext_dir.exists():
        return False, "目录已不存在"
    if _is_symlink_or_junction(ext_dir) or _is_symlink_or_junction(ext_dir.parent):
        return False, "安全保护：目录或其父目录为符号链接/目录联接，不清理"
    if not ext_dir.is_dir():
        return False, "目标不是目录"
    if not _is_valid_date_dir_name(ext_dir.name):
        return False, f"目录名 {ext_dir.name!r} 不符合 YYYY-MM-DD 日期格式，不清理"
    try:
        ext_res = ext_dir.resolve()
        root_res = root.resolve()
    except OSError as exc:
        return False, f"路径解析失败：{exc}"
    if ext_res.parent == ext_res:
        return False, "安全保护：拒绝清理文件系统根目录"
    if ext_res == root_res or ext_res in root_res.parents or root_res in ext_res.parents:
        return False, "安全保护：目标目录与项目根存在包含关系，不清理"
    try:
        if next(ext_dir.iterdir(), None) is not None:
            return False, "目录非空（仍含其他文件或子目录），保留不删"
        ext_dir.rmdir()
    except OSError as exc:
        return False, f"清理空日期目录未完成（已保留）：{exc}"
    return True, f"已自动清理外部空日期目录：`{ext_dir}`（已保留上级项目目录 `{ext_dir.parent}`）"


def _safe_backup_write(root: Path, cfg: hl.HandoffConfig, backup_root: Path, backup_base: Path, rel_path: str, data: bytes) -> Path:
    _, drop_sym_err = _assert_no_symlink_under_root(root, cfg.cloud_drop_dir)
    if drop_sym_err:
        raise RuntimeError(drop_sym_err)
    bak_rel = f"{cfg.cloud_drop_dir}/{BACKUP_SUBDIR}"
    bak_root_res, bak_sym_err = _assert_no_symlink_under_root(root, bak_rel)
    if bak_root_res is None:
        raise RuntimeError(bak_sym_err)
    root_res = root.resolve()
    bak_fp = (backup_base / rel_path).resolve()
    try:
        bak_fp.relative_to(bak_root_res)
        bak_fp.relative_to(root_res)
    except ValueError as exc:
        raise RuntimeError(f"安全拦截：备份路径越出项目内备份根目录：{bak_fp}") from exc
    _atomic_write_bytes(bak_fp, data)
    return bak_fp


def _rollback_written_files(
    rollback_log: dict[Path, Optional[bytes]],
    written_bytes: Mapping[Path, bytes | Sequence[bytes]],
    created_dirs: list[Path],
    archived_pairs: list[tuple[Path, Path]],
    created_backups: list[Path],
    backup_bases: Sequence[Path] | Path,
) -> list[str]:
    """Attempt safe rollback of archived ZIPs and written files using pre-replace snapshots (orig + expected versions).
    Verifies every file on disk; never clobbers unknown external modifications and reports every unverified/unrestored path."""
    failed: list[str] = []
    # 1. Move any already-archived ZIPs back into original location and verify each move!
    for orig_zp, arch_zp in reversed(archived_pairs):
        try:
            arch_exists = arch_zp.exists()
            orig_exists = orig_zp.exists()
            if not arch_exists and orig_exists:
                # Move had not happened before interruption -> original already intact
                continue
            if not arch_exists and not orig_exists:
                failed.append(f"归档包原位与目标位均缺失，状态未知：{orig_zp} / {arch_zp}")
                continue
            if orig_exists:
                failed.append(f"归档包原位已被新文件占用，未覆盖：{orig_zp}（已归档包保留于 {arch_zp}）")
                continue
            _safe_move_file(arch_zp, orig_zp)
            if not orig_zp.is_file() or arch_zp.exists():
                failed.append(f"归档包回退验真失败 {arch_zp} -> {orig_zp}")
        except OSError as exc:
            failed.append(f"归档包回退失败 {arch_zp} -> {orig_zp}（{exc}）")

    # 2. Verify and restore every file recorded in rollback_log strictly by disk bytes vs (orig, expected_versions).
    for fp, orig in reversed(list(rollback_log.items())):
        raw_exp = written_bytes.get(fp)
        if raw_exp is None:
            exp_versions: tuple[bytes, ...] = ()
        elif isinstance(raw_exp, (bytes, bytearray)):
            exp_versions = (bytes(raw_exp),)
        else:
            exp_versions = tuple(bytes(v) for v in raw_exp)

        try:
            exists = fp.exists()
            is_file = fp.is_file()
            cur_disk: Optional[bytes] = fp.read_bytes() if is_file else None

            # Already in exact pre-transaction state (e.g. interrupted before replace took effect)
            if orig is None and not exists:
                continue
            if orig is not None and is_file and cur_disk == orig:
                continue

            # Disk differs from pre-transaction state -> restore ONLY if disk matches an expected version written by THIS txn
            if not exp_versions:
                failed.append(f"文件 {fp} 未在本次写登记中但磁盘内容已偏离原值，未能确认完整回滚")
                continue
            if not is_file or cur_disk not in exp_versions:
                failed.append(f"文件 {fp} 处于未知状态或已被其他并发事务更新，为避免抹除已提交内容未执行覆盖恢复")
                continue

            if orig is None:
                fp.unlink()
                if fp.exists():
                    failed.append(f"文件删除回滚验真失败（仍存在）：{fp}")
            else:
                _atomic_write_bytes(fp, orig)
                if not fp.is_file() or fp.read_bytes() != orig:
                    failed.append(f"文件恢复回读验真失败（内容未还原为原值）：{fp}")
        except OSError as exc:
            failed.append(f"文件恢复失败 {fp}（{exc}）")

    # 3. Clean up newly created backup dirs ONLY if all business files were restored cleanly!
    base_list: list[Path] = [backup_bases] if isinstance(backup_bases, Path) else list(backup_bases)
    if not failed and created_backups:
        for bfp in reversed(created_backups):
            try:
                if bfp.is_file():
                    bfp.unlink()
            except OSError:
                pass
        for bdir in reversed(base_list):
            try:
                if bdir.is_dir():
                    shutil.rmtree(bdir, ignore_errors=True)
            except OSError:
                pass

    for d in reversed(created_dirs):
        try:
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass
    return failed


def _acquire_status_lock(root: Path, cfg: hl.HandoffConfig) -> hl.StatusLockHandle:
    lock_handle, _ = hl.acquire_status_lock(root, cfg)
    return lock_handle


def _release_status_lock(
    lock_handle: Optional[hl.StatusLockHandle | Path],
    *,
    remove_empty_parent: bool = False,
) -> None:
    hl.release_status_lock(lock_handle, remove_empty_parent=remove_empty_parent)


def _write_status_under_held_lock(
    root: Path,
    new_blocks: Sequence[str],
    today: date,
    *,
    on_before_replace: Optional[Callable[[Optional[bytes], bytes], None]] = None,
) -> Optional[tuple[Optional[bytes], bytes]]:
    """Read, merge, and atomically replace STATUS.md while caller holds the transaction-scoped status lock.
    Invokes `on_before_replace(pre_write_bytes_or_None, expected_bytes)` immediately BEFORE `os.replace()`
    so interruptions at/after replace are always tracked for verified rollback.
    Returns (pre_write_bytes_or_None, written_bytes) if a write occurred, else None."""
    status_fp = root / "STATUS.md"
    for _attempt in range(4):
        existed = status_fp.is_file()
        live_before = status_fp.read_bytes() if existed else b""
        merged_bytes, added_cnt, _ = pure_append_status_bytes(live_before, new_blocks, today)
        if added_cnt <= 0:
            return None
        status_fp.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(status_fp.parent), prefix=f".{status_fp.name}.", suffix=".tmp")
        fd_owned = True
        try:
            try:
                fh = os.fdopen(fd, "wb")
            except BaseException:
                try:
                    os.close(fd)
                except OSError:
                    pass
                fd_owned = False
                raise
            fd_owned = False
            with fh:
                fh.write(merged_bytes)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            live_check = status_fp.read_bytes() if status_fp.is_file() else b""
            if live_check != live_before:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                continue
            pre_val: Optional[bytes] = live_before if existed else None
            if on_before_replace is not None:
                on_before_replace(pre_val, merged_bytes)
            os.replace(tmp_name, status_fp)
            return pre_val, merged_bytes
        except BaseException:
            if fd_owned:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    raise RuntimeError("STATUS.md 在提交替换窗口内持续发生并发修改，已中止合入以防丢失并发交接")


def cmd_apply(args: argparse.Namespace) -> int:
    root = Path(args.path).expanduser().resolve()
    if not root.is_dir():
        print(f"错误：项目根不是目录：{root}", file=sys.stderr)
        return 2
    if getattr(args, "all_lines", False):
        if args.drop:
            print("错误：--all-lines 与 --drop 不能同时指定。", file=sys.stderr)
            return 2
        disc = _discover_multi_lines(root)
        if disc is None:
            return 2
        lines, missing_lines = disc
        rc = 0
        if missing_lines:
            print("错误：根索引存在缺失子线目录：" + "、".join(missing_lines), file=sys.stderr)
            rc = 1
        if not lines:
            print("错误：根索引未发现任何有效子线目录，未执行合入。", file=sys.stderr)
            return 1
        for rel_dir, line_dir in lines:
            print(f"\n>>> [{rel_dir}]")
            sub_ns = argparse.Namespace(
                path=str(line_dir),
                drop=None,
                dry_run=args.dry_run,
                force=args.force,
                no_sync=args.no_sync,
                no_archive=getattr(args, "no_archive", False),
                keep_zip=getattr(args, "keep_zip", False),
                archive_external=getattr(args, "archive_external", False),
                today=args.today,
                all_lines=False,
            )
            sub_rc = cmd_apply(sub_ns)
            if sub_rc != 0:
                rc = sub_rc
        return rc
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    cfg = hl.load_handoff_config(root)
    for w in cfg.warnings:
        print(f"提示：{w}", file=sys.stderr)

    drop_args = args.drop if isinstance(args.drop, list) else ([args.drop] if args.drop else [])
    if drop_args:
        resolved_targets, res_err = _resolve_drop_targets(root, cfg, drop_args)
        if resolved_targets is None:
            print(f"错误：{res_err}", file=sys.stderr)
            return 2
        if not resolved_targets:
            print("指定投递目录下暂无待合入的云端投递包。")
            return 0
    else:
        resolved_targets = [(zp, "project_drop", None) for zp in hl.list_pending_cloud_drops(root, cfg)]
        if not resolved_targets:
            print(f"{cfg.cloud_drop_dir}/ 下暂无待合入的云端投递包。")
            return 0

    # Phase 1: Fail-closed ledger validation + full sequential pre-flight simulation BEFORE writing a single byte!
    prefix = "[DRY-RUN] " if args.dry_run else ""
    ledger_entries, ledger_by_id, ledger_err = load_applied_ledger(root, cfg)
    if ledger_entries is None:
        print(f"{prefix}❌ 拦截合入（台账损坏或非法，未写入任何字节）：{ledger_err}", file=sys.stderr)
        return 1

    virtual_fs: dict[str, tuple[str, bytes]] = {}
    batch_ledger_view: dict[str, dict[str, Any]] = dict(ledger_by_id)
    planned: list[tuple[Path, str, Optional[Path], DropInspection]] = []
    for zp, arc_mode, ext_dir_ref in resolved_targets:
        ins = inspect_drop_package(
            zp,
            root,
            cfg,
            today,
            force=args.force,
            virtual_fs=virtual_fs,
            ledger_by_id=batch_ledger_view,
        )
        if ins.status in ("CONFLICT", "INVALID"):
            print(f"{prefix}❌ 拦截 `{zp.name}`（{ins.status}，未写入任何字节）：", file=sys.stderr)
            for err in ins.errors:
                print(f"   - {err}", file=sys.stderr)
            return 1
        planned.append((zp, arc_mode, ext_dir_ref, ins))
        batch_ledger_view[ins.drop_id] = {"applied_at": "同批前序包"}
        if ins.status == "READY":
            _apply_inspection_to_virtual_fs(ins, virtual_fs)

    if args.dry_run:
        for zp, _, _, ins in planned:
            print(f"[DRY-RUN] 处理 `{zp.name}`（{ins.drop_id} | {ins.role} | {ins.actor_summary}）：")
            for act in ins.actions:
                print(f"   {act}")
        print(f"[DRY-RUN] 预检全部通过（共 {len(resolved_targets)} 个投递包可安全合入）。")
        return 0

    # Phase 2: Transactional commit with symlink/junction-free backup/archive/ledger guard, per-drop backup dir,
    # live pre-commit re-check, transaction-scoped lock, strict sync verification, and safe non-clobbering rollback
    applied_dir = root / cfg.cloud_drop_dir / hl.CLOUD_DROP_APPLIED_SUBDIR
    backup_root = root / cfg.cloud_drop_dir / BACKUP_SUBDIR
    ledger_fp = root / cfg.cloud_drop_dir / LEDGER_FILENAME
    backup_ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")

    rollback_log: dict[Path, Optional[bytes]] = {}
    written_bytes: dict[Path, list[bytes]] = {}
    created_dirs: list[Path] = []
    created_backups: list[Path] = []
    created_backup_bases: list[Path] = []
    backed_up_rel_ci: set[str] = set()
    archived_pairs: list[tuple[Path, Path]] = []
    moved_ext_dirs: dict[str, Path] = {}
    touched_cards_or_board = False
    skip_archive = bool(getattr(args, "no_archive", False) or getattr(args, "keep_zip", False))
    held_status_lock: Optional[hl.StatusLockHandle] = None
    drop_root_existed_before = (root / cfg.cloud_drop_dir).exists()

    def _record_expected_write(fp: Path, data: bytes) -> None:
        vers = written_bytes.setdefault(fp, [])
        if data not in vers:
            vers.append(data)

    def _record_before_write(fp: Path) -> None:
        if fp not in rollback_log:
            rollback_log[fp] = fp.read_bytes() if fp.is_file() else None
            p = fp.parent
            missing_chain: list[Path] = []
            while p != root and not p.exists():
                missing_chain.append(p)
                p = p.parent
            for md in reversed(missing_chain):
                if md not in created_dirs:
                    created_dirs.append(md)

    def _backup_original_once(rel_path: str, dst_fp: Path, drop_backup_base: Path) -> None:
        key_ci = rel_path.casefold()
        if key_ci in backed_up_rel_ci:
            return
        orig_bytes = rollback_log.get(dst_fp)
        if orig_bytes is None and dst_fp.is_file():
            orig_bytes = dst_fp.read_bytes()
        if orig_bytes is not None:
            if not backup_root.exists() and backup_root not in created_dirs:
                created_dirs.append(backup_root)
            bfp = _safe_backup_write(root, cfg, backup_root, drop_backup_base, rel_path, orig_bytes)
            created_backups.append(bfp)
            if drop_backup_base not in created_backup_bases:
                created_backup_bases.append(drop_backup_base)
            backed_up_rel_ci.add(key_ci)

    def _verify_live_pre_sha(rel_p: str, exp_pre_sha: Optional[str]) -> None:
        fp = root / rel_p
        cur_sha = sha256_bytes(fp.read_bytes()) if fp.is_file() else None
        if cur_sha != exp_pre_sha:
            raise RuntimeError(f"提交期并发冲突：{rel_p} 在预检与写入之间被外部进程修改，已中止合入")

    try:
        # Hold transaction-scoped kernel-backed lock BEFORE reading/writing STATUS.md, moving ZIPs, or updating ledger!
        held_status_lock = _acquire_status_lock(root, cfg)

        # Clean up / roll back any interrupted half-written archive_status transaction left by a crashed process
        hl.reconcile_status_archive_txn(
            root,
            cfg,
            root / "STATUS.md",
            dry_run=False,
            allow_forward_incomplete=False,
        )

        # Live re-check ledger under lock to eliminate TOCTOU replay races
        live_entries, live_by_id, live_led_err = load_applied_ledger(root, cfg)
        if live_entries is None:
            raise RuntimeError(f"提交期台账校验失败：{live_led_err}")
        for _, _, _, ins in planned:
            if ins.drop_id in live_by_id:
                raise RuntimeError(f"提交期并发重放拦截：drop_id={ins.drop_id} 已由并发事务写入台账")

        to_archive: list[tuple[Path, str, Optional[Path], DropInspection]] = []
        last_status_committed: Optional[bytes] = None
        for zp, arc_mode, ext_dir_ref, ins in planned:
            print(f"处理 `{zp.name}`（{ins.drop_id} | {ins.role} | {ins.actor_summary}）：")
            for act in ins.actions:
                print(f"   {act}")

            drop_backup_base = backup_root / f"{ins.drop_id}__bak_{backup_ts}_{secrets.token_hex(3)}"

            for rel_p, data, need_bak in ins.deliverable_writes:
                if rel_p in ins.expected_pre_sha:
                    _verify_live_pre_sha(rel_p, ins.expected_pre_sha[rel_p])
                dst_fp = root / rel_p
                _record_before_write(dst_fp)
                if need_bak:
                    _backup_original_once(rel_p, dst_fp, drop_backup_base)
                _record_expected_write(dst_fp, data)
                _atomic_write_bytes(dst_fp, data)
                if _rel_ci_is_same_or_under(rel_p, cfg.cards_dir):
                    touched_cards_or_board = True

            for rel_u, data, need_bak in ins.controlled_writes:
                if rel_u in ins.expected_pre_sha:
                    _verify_live_pre_sha(rel_u, ins.expected_pre_sha[rel_u])
                dst_fp = root / rel_u
                _record_before_write(dst_fp)
                if need_bak:
                    _backup_original_once(rel_u, dst_fp, drop_backup_base)
                _record_expected_write(dst_fp, data)
                _atomic_write_bytes(dst_fp, data)
                if _rel_ci_is_same_or_under(rel_u, cfg.cards_dir) or rel_u.casefold() == "agents.md":
                    touched_cards_or_board = True

            if ins.card_write is not None:
                card_fp, card_rel, card_bytes, card_need_bak = ins.card_write
                if card_rel in ins.expected_pre_sha:
                    _verify_live_pre_sha(card_rel, ins.expected_pre_sha[card_rel])
                _record_before_write(card_fp)
                if card_need_bak:
                    _backup_original_once(card_rel, card_fp, drop_backup_base)
                _record_expected_write(card_fp, card_bytes)
                _atomic_write_bytes(card_fp, card_bytes)
                touched_cards_or_board = True

            if ins.status_new_blocks:
                status_fp = root / "STATUS.md"

                def _on_status_before_replace(pre_st: Optional[bytes], exp_st: bytes) -> None:
                    if last_status_committed is not None and pre_st != last_status_committed:
                        raise RuntimeError(
                            "检测到同一批次多包合入期间 STATUS.md 被外部进程绕过协同锁修改，"
                            "为保全外部写入已中止本次后续合入（未覆盖 STATUS.md）"
                        )
                    if status_fp not in rollback_log:
                        rollback_log[status_fp] = pre_st
                    _record_expected_write(status_fp, exp_st)

                st_res = _write_status_under_held_lock(
                    root,
                    ins.status_new_blocks,
                    today,
                    on_before_replace=_on_status_before_replace,
                )
                if st_res is not None:
                    pre_st, new_st = st_res
                    if status_fp not in rollback_log:
                        rollback_log[status_fp] = pre_st
                    _record_expected_write(status_fp, new_st)
                    last_status_committed = new_st

            to_archive.append((zp, arc_mode, ext_dir_ref, ins))

        # Sync board & index BEFORE archiving any ZIPs or writing ledger; fail-closed on any sync error/drift!
        # Explicitly disable STATUS.md auto-archive (--no-auto-archive / auto_archive=False) so cloud_drop apply's
        # atomic transaction & rollback stays strictly decoupled from status archiving.
        if touched_cards_or_board and not args.no_sync and sb is not None:
            for sync_rel in ("AGENTS.md", cfg.index_file):
                _record_before_write(root / sync_rel)

            def _on_sync_before_write(wfp: Path, wdata: bytes) -> None:
                _record_before_write(wfp)
                _record_expected_write(wfp, wdata)

            def _on_sync_written(wfp: Path, wdata: bytes) -> None:
                _record_expected_write(wfp, wdata)

            sres = sb.sync_project(
                root,
                cfg=cfg,
                auto_archive=False,
                on_before_write=_on_sync_before_write,
                on_file_written=_on_sync_written,
            )
            for updated_rel in sres.updated_files:
                ufp = root / updated_rel
                if ufp not in written_bytes and ufp.is_file():
                    _record_expected_write(ufp, ufp.read_bytes())
            sync_errs = [*sres.errors, *sres.dup_issues, *sres.unparsed_files]
            if not sres.ok or sync_errs:
                raise RuntimeError("看板/索引自动同步失败：" + "；".join(sync_errs))
            sres_chk = sb.sync_project(root, check_only=True, cfg=cfg, auto_archive=False)
            chk_errs = [*sres_chk.errors, *sres_chk.dup_issues, *sres_chk.unparsed_files, *(f"漂移:{f}" for f in sres_chk.drifted_files)]
            if not sres_chk.ok or chk_errs:
                raise RuntimeError("看板/索引同步后只读复核未通过：" + "；".join(chk_errs))
            if sres.updated_files:
                print("看板自动同步已更新：" + "、".join(sres.updated_files))

        # Move processed ZIPs into project `<cloud_drop_dir>/_已合入/` (unified for internal & external drops)
        applied_at_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        new_ledger_entries: list[dict[str, Any]] = []
        for zp, arc_mode, ext_dir_ref, ins in to_archive:
            archive_name = zp.name
            if not skip_archive:
                def _on_before_move(src_z: Path, dst_z: Path) -> None:
                    archived_pairs.append((src_z, dst_z))

                archived_zp = _move_to_applied(
                    root,
                    cfg,
                    zp,
                    applied_dir,
                    created_dirs=created_dirs,
                    on_before_move=_on_before_move,
                )
                if archived_zp is not None:
                    if (zp, archived_zp) not in archived_pairs:
                        archived_pairs.append((zp, archived_zp))
                    archive_name = archived_zp.name
                    print(f"   → 已搬入项目归档 `{archived_zp.relative_to(root).as_posix()}`")
                    if arc_mode == "external_dir" and ext_dir_ref is not None:
                        ext_key = os.path.normcase(str(ext_dir_ref.resolve()))
                        moved_ext_dirs[ext_key] = ext_dir_ref
            new_ledger_entries.append(
                _build_ledger_entry(
                    drop_id=ins.drop_id,
                    applied_at=applied_at_iso,
                    card=ins.card_id,
                    role=ins.role,
                    family=ins.actor_family,
                    tool=ins.actor_tool,
                    model=ins.actor_model,
                    scope_anchor=ins.scope_anchor,
                    archive_name=archive_name,
                    deliverables=ins.deliverable_paths,
                    source_kind=arc_mode,
                )
            )

        # Atomically append applied_ledger.jsonl & verify strict read-back inside transaction
        _record_before_write(ledger_fp)
        updated_ledger_bytes = serialize_ledger_entries([*live_entries, *new_ledger_entries])
        _record_expected_write(ledger_fp, updated_ledger_bytes)
        _atomic_write_bytes(ledger_fp, updated_ledger_bytes)
        chk_entries, chk_by_id, chk_err = load_applied_ledger(root, cfg)
        if chk_entries is None:
            raise RuntimeError(f"台账写入后复核失败：{chk_err}")
        for ne in new_ledger_entries:
            if ne["drop_id"] not in chk_by_id:
                raise RuntimeError(f"台账写入后缺失记录：{ne['drop_id']}")
    except BaseException as exc:
        failed_rec = _rollback_written_files(
            rollback_log,
            written_bytes,
            created_dirs,
            archived_pairs,
            created_backups,
            created_backup_bases,
        )
        _release_status_lock(
            held_status_lock,
            remove_empty_parent=(not failed_rec and not drop_root_existed_before),
        )
        held_status_lock = None
        if failed_rec:
            existing_baks = [str(b) for b in created_backup_bases if b.exists()]
            bak_info = f"备份保留于 {', '.join(existing_baks)}" if existing_baks else "本次更新未触发原件备份"
            print(
                f"❌ 合入失败（{exc}），且回滚部分失败（{bak_info}）——以下路径未恢复：",
                file=sys.stderr,
            )
            for item in failed_rec:
                print(f"   - {item}", file=sys.stderr)
        else:
            print(f"❌ 合入过程中发生异常（已完整回滚全部文件、台账与归档包并清理临时备份）：{exc}", file=sys.stderr)
        return 1
    finally:
        _release_status_lock(held_status_lock)

    # Only AFTER full transactional commit succeeds: safely clean up emptied YYYY-MM-DD external inbox date dirs
    if not skip_archive and moved_ext_dirs:
        for ext_dir in moved_ext_dirs.values():
            cleaned, msg = _maybe_cleanup_external_date_dir(ext_dir, root)
            if cleaned:
                print(f"   → {msg}")

    print(f"合入完成：成功处理 {len(planned)} 个云端投递包（台账已记录至 `{cfg.cloud_drop_dir}/{LEDGER_FILENAME}`）。")
    return 0


# =====================================================================
# Subcommand 4: `purge` (Post-Closeout Archive & Backup Cleanup)
# =====================================================================


def _resolve_card_purge_status(
    root: Path,
    cfg: hl.HandoffConfig,
    card_id: str,
) -> tuple[str, str, str, str]:
    """Verify whether `card_id` is unambiguously CLOSED (`✅` or `🗄`) across active `cards_dir` and `archived_cards_dir`.
    Returns (verdict, state_sym, rel_path, reason).
    verdict in ('CLOSED', 'ACTIVE', 'MISSING', 'AMBIGUOUS', 'UNCONFIRMABLE')."""
    cid_upper = card_id.strip().upper()
    if not cid_upper:
        return "UNCONFIRMABLE", "", "", "投递包未关联任务卡号，无法确认收口状态"

    search_dirs: list[tuple[str, Path]] = []
    for rel_dir in (cfg.cards_dir, cfg.archived_cards_dir):
        res_d, sym_err = _assert_no_symlink_under_root(root, rel_dir)
        if res_d is None:
            return "UNCONFIRMABLE", "", "", f"任务卡目录安全校验失败：{sym_err}"
        d_path = root / rel_dir
        if d_path.exists() and not d_path.is_dir():
            return "UNCONFIRMABLE", "", "", f"任务卡目录路径不是目录：{rel_dir}"
        if d_path.is_dir():
            search_dirs.append((rel_dir, d_path))

    matches: list[tuple[Path, str, str]] = []  # (fp, rel_path, text)
    seen_fp_norm: set[str] = set()
    for _, d_path in search_dirs:
        for fp in sorted(d_path.glob("*.md"), key=lambda p: p.name.casefold()):
            if fp.name == hl.ARCHIVED_INDEX_FILENAME or "复核" in fp.stem:
                continue
            if _is_symlink_or_junction(fp):
                return "UNCONFIRMABLE", "", "", f"任务卡目录含符号链接：{fp.name}"
            if not fp.is_file():
                continue
            fp_norm = os.path.normcase(str(fp.resolve()))
            if fp_norm in seen_fp_norm:
                continue
            try:
                rel_fp = fp.resolve().relative_to(root.resolve()).as_posix()
            except ValueError:
                continue
            text = hl.read_utf8(fp)
            hdr = hl.parse_card_header(text, fp.stem)
            stem_cid = hl.extract_card_id(fp.stem).strip().upper()
            hdr_cid = (hdr.card_id or "").strip().upper()
            if cid_upper in (stem_cid, hdr_cid):
                if hdr.cid_mismatch:
                    return "UNCONFIRMABLE", "", rel_fp, f"任务卡 {rel_fp} 文件名卡号与一级标题卡号不一致"
                seen_fp_norm.add(fp_norm)
                matches.append((fp, rel_fp, text))

    if not matches:
        return "MISSING", "", "", f"未在 {cfg.cards_dir} 或 {cfg.archived_cards_dir} 找到任务卡 {card_id}"
    if len(matches) > 1:
        rels = "、".join(m[1] for m in matches)
        return "AMBIGUOUS", "", rels, f"任务卡 {card_id} 存在多份文件（{rels}），无法唯一判定状态"

    _, rel_fp, text = matches[0]
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    span, span_err = _find_unique_progress_section_span(norm)
    if span is None:
        return "UNCONFIRMABLE", "", rel_fp, f"任务卡 {rel_fp} 进度回写节异常（{span_err}）"
    sec_s, sec_e = span
    lines = norm.splitlines()
    vis = _visible_progress_line_indices(norm, sec_s, sec_e)
    st_lines = [
        lines[i]
        for i in range(sec_s + 1, sec_e)
        if i in vis and lines[i] and lines[i][0] not in (" ", "\t", ">") and hl.CARD_STATE_LINE_RE.match(lines[i])
    ]
    if len(st_lines) != 1:
        return "UNCONFIRMABLE", "", rel_fp, f"任务卡 {rel_fp} 可见顶格状态行数量异常（{len(st_lines)} 条）"

    st_sym = hl.parse_card_state(norm)
    if st_sym in hl.CLOSED:
        return "CLOSED", st_sym, rel_fp, ""
    if st_sym:
        return "ACTIVE", st_sym, rel_fp, f"目标卡 {card_id} 当前状态为 {st_sym}（非 ✅已收口 / 🗄️作废），禁止清理"
    return "UNCONFIRMABLE", "", rel_fp, f"无法解析任务卡 {rel_fp} 的状态符号"


def _read_zip_manifest_for_purge(zip_path: Path, cfg: hl.HandoffConfig) -> tuple[Optional[dict[str, Any]], str]:
    if _is_symlink_or_junction(zip_path):
        return None, f"归档包为符号链接/目录联接：{zip_path.name}"
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_MEMBERS:
                return None, "ZIP 条目数超限"
            names = {zi.filename for zi in infos}
            if MANIFEST_NAME not in names:
                return None, f"缺少 {MANIFEST_NAME}"
            raw_m = zf.read(MANIFEST_NAME).decode("utf-8-sig")
            manifest = _strict_json_loads(raw_m)
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError, ValueError, json.JSONDecodeError, RuntimeError, zlib.error) as exc:
        return None, f"读取清单失败（{exc}）"

    if not isinstance(manifest, dict) or manifest.get("tool") != "multi-agent-project/cloud_drop":
        return None, "非合法 cloud_drop 清单"
    did = manifest.get("drop_id")
    if not isinstance(did, str) or not _SAFE_DROP_ID_RE.fullmatch(did) or ".." in did:
        return None, f"清单 drop_id 非法：{did!r}"
    actor = manifest.get("actor")
    if not isinstance(actor, dict):
        return None, "清单 actor 缺失或非对象"
    role = actor.get("role")
    tool = actor.get("tool")
    model = actor.get("model")
    raw_fam = actor.get("family")
    if (
        not isinstance(role, str)
        or role not in VALID_ROLES
        or not isinstance(tool, str)
        or not tool.strip()
        or not isinstance(model, str)
        or not model.strip()
        or not isinstance(raw_fam, str)
        or not raw_fam.strip()
    ):
        return None, "清单 actor 字段不完整"
    norm_fam = hl.normalize_family_name(raw_fam.strip(), custom_families=cfg.custom_families) or raw_fam.strip()

    cp = manifest.get("card_patch")
    card_id = ""
    if isinstance(cp, dict) and isinstance(cp.get("card_id"), str):
        card_id = cp["card_id"].strip()

    raw_delivs = manifest.get("deliverables")
    deliv_list: list[str] = []
    if isinstance(raw_delivs, dict):
        for k in sorted(raw_delivs.keys()):
            if isinstance(k, str) and k.strip() and not _ANY_LINEBREAK_RE.search(k):
                deliv_list.append(k.strip())

    created_at = manifest.get("created_at")
    if not isinstance(created_at, str) or not created_at.strip() or _ANY_LINEBREAK_RE.search(created_at):
        try:
            mtime = datetime.fromtimestamp(zip_path.stat().st_mtime, tz=timezone.utc)
            created_at = mtime.strftime("%Y-%m-%dT%H:%M:%SZ")
        except OSError:
            created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    scope_anchor = manifest.get("scope_anchor")
    if not isinstance(scope_anchor, str) or _ANY_LINEBREAK_RE.search(scope_anchor):
        scope_anchor = ""

    return {
        "drop_id": did,
        "card": card_id,
        "role": role,
        "family": norm_fam,
        "tool": tool.strip(),
        "model": model.strip(),
        "scope_anchor": scope_anchor.strip(),
        "applied_at": created_at.strip(),
        "deliverables": deliv_list,
    }, ""


def _backup_matches_drop_id(entry_name: str, drop_id: str) -> bool:
    en = entry_name.casefold()
    dn = drop_id.casefold()
    return en == dn or en.startswith(dn + "_") or en.startswith(dn + "-") or en.startswith(dn + ".")


def cmd_purge(args: argparse.Namespace) -> int:
    if getattr(args, "dry_run", False) and getattr(args, "apply", False):
        print("错误：--dry-run 与 --apply 不能同时指定。", file=sys.stderr)
        return 2
    raw_cards = getattr(args, "card", None) or []
    closed_only = bool(getattr(args, "closed", False))
    if not raw_cards and not closed_only:
        print("错误：purge 须至少指定 --card T<编号> 或 --closed。", file=sys.stderr)
        return 2
    requested_cards: list[str] = []
    for rc_item in raw_cards:
        cleaned_c = (rc_item or "").strip()
        if not cleaned_c:
            print("错误：--card 参数不能为空白。", file=sys.stderr)
            return 2
        if cleaned_c.upper() not in {x.upper() for x in requested_cards}:
            requested_cards.append(cleaned_c)

    root = Path(args.path).expanduser().resolve()
    if not root.is_dir():
        print(f"错误：项目根不是目录：{root}", file=sys.stderr)
        return 2
    cfg = hl.load_handoff_config(root)
    for w in cfg.warnings:
        print(f"提示：{w}", file=sys.stderr)

    # 1. Fail-closed ledger & drop-directory symlink/junction validation
    ledger_entries, ledger_by_id, ledger_err = load_applied_ledger(root, cfg)
    if ledger_entries is None:
        print(f"❌ purge 中止（台账损坏或非法，未删除任何文件）：{ledger_err}", file=sys.stderr)
        return 1

    applied_rel = f"{cfg.cloud_drop_dir}/{hl.CLOUD_DROP_APPLIED_SUBDIR}"
    applied_res, app_sym_err = _assert_no_symlink_under_root(root, applied_rel)
    if applied_res is None:
        print(f"❌ purge 中止（{app_sym_err}）", file=sys.stderr)
        return 1
    backup_rel = f"{cfg.cloud_drop_dir}/{BACKUP_SUBDIR}"
    backup_res, bak_sym_err = _assert_no_symlink_under_root(root, backup_rel)
    if backup_res is None:
        print(f"❌ purge 中止（{bak_sym_err}）", file=sys.stderr)
        return 1

    applied_dir = root / applied_rel
    backup_root = root / backup_rel
    ledger_fp = root / cfg.cloud_drop_dir / LEDGER_FILENAME
    do_apply = bool(getattr(args, "apply", False))

    # Cache card status resolution across active & archived card directories
    card_status_cache: dict[str, tuple[str, str, str, str]] = {}

    def _get_card_status(cid: str) -> tuple[str, str, str, str]:
        k = cid.strip().upper()
        if k not in card_status_cache:
            card_status_cache[k] = _resolve_card_purge_status(root, cfg, cid)
        return card_status_cache[k]

    req_upper_set = {c.upper() for c in requested_cards}
    skipped_protected: list[dict[str, Any]] = []
    explicit_card_rejected = False
    for req_c in requested_cards:
        verdict, st_sym, rel_cp, reason = _get_card_status(req_c)
        if verdict != "CLOSED":
            explicit_card_rejected = True
            skipped_protected.append({
                "kind": "card",
                "path": rel_cp,
                "card": req_c,
                "card_state": st_sym or verdict,
                "drop_id": "",
                "reason": reason,
            })

    # Map ledger entries by archive_name for fallback matching
    ledger_by_archive: dict[str, list[dict[str, Any]]] = {}
    for le in ledger_entries:
        an = str(le.get("archive_name") or "").strip()
        if an:
            ledger_by_archive.setdefault(an.casefold(), []).append(le)

    # 2. Scan `_已合入/*.zip`
    archive_zips: list[Path] = []
    if applied_dir.exists():
        if not applied_dir.is_dir():
            print(f"❌ purge 中止：{applied_rel} 不是目录", file=sys.stderr)
            return 1
        archive_zips = sorted(applied_dir.glob("*.zip"), key=lambda p: p.name.casefold())

    purgeable_archives: list[dict[str, Any]] = []
    backfill_candidates: dict[str, dict[str, Any]] = {}  # drop_id -> ledger_entry
    purgeable_drop_ids: dict[str, str] = {}  # drop_id -> card_id
    protected_drop_ids: set[str] = set()
    seen_legacy_drop_ids: dict[str, str] = {}  # drop_id -> first zip name

    for zp in archive_zips:
        rel_zp = f"{applied_rel}/{zp.name}"
        if _is_symlink_or_junction(zp):
            skipped_protected.append({
                "kind": "archive_zip",
                "path": rel_zp,
                "card": "",
                "card_state": "",
                "drop_id": "",
                "reason": "安全保护：归档包为符号链接/目录联接，拒绝清理",
            })
            continue
        if not zp.is_file():
            continue

        z_meta, z_err = _read_zip_manifest_for_purge(zp, cfg)
        led_entry: Optional[dict[str, Any]] = None
        if z_meta is not None:
            led_entry = ledger_by_id.get(z_meta["drop_id"])
        else:
            cand_les = ledger_by_archive.get(zp.name.casefold(), [])
            if len(cand_les) == 1:
                led_entry = cand_les[0]

        if z_meta is None and led_entry is None:
            skipped_protected.append({
                "kind": "archive_zip",
                "path": rel_zp,
                "card": "",
                "card_state": "",
                "drop_id": "",
                "reason": f"无法确认归档包身份与卡号（{z_err}），保护不删",
            })
            continue

        # Cross-check consistency if both ledger & manifest exist
        if z_meta is not None and led_entry is not None:
            l_card = str(led_entry.get("card") or "").strip()
            z_card = str(z_meta.get("card") or "").strip()
            if l_card and z_card and l_card.upper() != z_card.upper():
                protected_drop_ids.add(z_meta["drop_id"])
                skipped_protected.append({
                    "kind": "archive_zip",
                    "path": rel_zp,
                    "card": l_card,
                    "card_state": "",
                    "drop_id": z_meta["drop_id"],
                    "reason": f"台账卡号（{l_card}）与 ZIP 清单卡号（{z_card}）冲突，保护不删",
                })
                continue

        drop_id = str(led_entry["drop_id"]) if led_entry is not None else str(z_meta["drop_id"])  # type: ignore[index]
        card_id = (
            str(led_entry.get("card") or "").strip()
            if led_entry is not None
            else str(z_meta.get("card") or "").strip()  # type: ignore[union-attr]
        )

        # Check scope filter (--card vs --closed)
        in_scope = closed_only or (bool(card_id) and card_id.upper() in req_upper_set)
        if not in_scope:
            protected_drop_ids.add(drop_id)
            continue

        verdict, st_sym, rel_cp, reason = _get_card_status(card_id)
        if verdict != "CLOSED":
            protected_drop_ids.add(drop_id)
            skipped_protected.append({
                "kind": "archive_zip",
                "path": rel_zp,
                "card": card_id,
                "card_state": st_sym or verdict,
                "drop_id": drop_id,
                "reason": reason,
            })
            continue

        # Legacy ZIP without ledger record: prepare validated backfill record
        needs_backfill = led_entry is None
        if needs_backfill:
            assert z_meta is not None
            if drop_id in seen_legacy_drop_ids:
                protected_drop_ids.add(drop_id)
                skipped_protected.append({
                    "kind": "archive_zip",
                    "path": rel_zp,
                    "card": card_id,
                    "card_state": st_sym,
                    "drop_id": drop_id,
                    "reason": f"与另一旧归档包 {seen_legacy_drop_ids[drop_id]} 存在重复 drop_id，拒绝自动回填删除",
                })
                continue
            try:
                bf_entry = _build_ledger_entry(
                    drop_id=drop_id,
                    applied_at=z_meta["applied_at"],
                    card=card_id,
                    role=z_meta["role"],
                    family=z_meta["family"],
                    tool=z_meta["tool"],
                    model=z_meta["model"],
                    scope_anchor=z_meta["scope_anchor"],
                    archive_name=zp.name,
                    deliverables=z_meta["deliverables"],
                    source_kind="backfill",
                    backfilled=True,
                )
            except Exception as exc:
                protected_drop_ids.add(drop_id)
                skipped_protected.append({
                    "kind": "archive_zip",
                    "path": rel_zp,
                    "card": card_id,
                    "card_state": st_sym,
                    "drop_id": drop_id,
                    "reason": f"旧包台账回填校验失败（{exc}），保护不删",
                })
                continue
            seen_legacy_drop_ids[drop_id] = zp.name
            backfill_candidates[drop_id] = bf_entry

        purgeable_drop_ids[drop_id] = card_id
        purgeable_archives.append({
            "kind": "archive_zip",
            "path": rel_zp,
            "_abs": zp,
            "card": card_id,
            "card_state": st_sym,
            "card_path": rel_cp,
            "drop_id": drop_id,
            "size": zp.stat().st_size,
            "backfill_ledger": needs_backfill,
            "deleted": False,
        })

    # Also classify ALL ledger entries (including already-purged ZIPs that may still have orphan `_覆盖备份/<drop_id>*`)
    for le in ledger_entries:
        did = str(le["drop_id"])
        cid = str(le.get("card") or "").strip()
        if did in purgeable_drop_ids or did in protected_drop_ids:
            continue
        in_scope = closed_only or (bool(cid) and cid.upper() in req_upper_set)
        if not in_scope:
            protected_drop_ids.add(did)
            continue
        verdict, _, _, _ = _get_card_status(cid)
        if verdict == "CLOSED":
            purgeable_drop_ids[did] = cid
        else:
            protected_drop_ids.add(did)

    # 3. Scan `_覆盖备份/<drop_id>*` strictly scoped to purgeable_drop_ids without colliding with protected_drop_ids
    purgeable_backups: list[dict[str, Any]] = []
    if backup_root.exists():
        if not backup_root.is_dir():
            print(f"❌ purge 中止：{backup_rel} 不是目录", file=sys.stderr)
            return 1
        for entry in sorted(backup_root.iterdir(), key=lambda p: p.name.casefold()):
            rel_entry = f"{backup_rel}/{entry.name}"
            if _is_symlink_or_junction(entry):
                skipped_protected.append({
                    "kind": "backup_entry",
                    "path": rel_entry,
                    "card": "",
                    "card_state": "",
                    "drop_id": "",
                    "reason": "安全保护：覆盖备份条目为符号链接/目录联接，拒绝清理",
                })
                continue
            matched_purge = [d for d in purgeable_drop_ids if _backup_matches_drop_id(entry.name, d)]
            if not matched_purge:
                continue
            matched_prot = [d for d in protected_drop_ids if _backup_matches_drop_id(entry.name, d)]
            if matched_prot:
                skipped_protected.append({
                    "kind": "backup_entry",
                    "path": rel_entry,
                    "card": purgeable_drop_ids[matched_purge[0]],
                    "card_state": "",
                    "drop_id": matched_purge[0],
                    "reason": f"备份前缀同时匹配受保护 drop_id（{matched_prot[0]}），防误删保护",
                })
                continue
            # Prefer longest matching drop_id
            best_did = max(matched_purge, key=len)
            purgeable_backups.append({
                "kind": "backup_entry",
                "path": rel_entry,
                "_abs": entry,
                "card": purgeable_drop_ids[best_did],
                "drop_id": best_did,
                "deleted": False,
            })

    # 4. Execute backfill -> archive deletion -> backup deletion ONLY when --apply is set
    backfilled_drop_ids: list[str] = []
    deleted_archives: list[str] = []
    deleted_backups: list[str] = []
    ledger_res_norm = os.path.normcase(str(ledger_fp.resolve()))

    if do_apply and (purgeable_archives or purgeable_backups):
        held_lock: Optional[hl.StatusLockHandle] = None
        try:
            held_lock = _acquire_status_lock(root, cfg)
            live_entries, live_by_id, live_err = load_applied_ledger(root, cfg)
            if live_entries is None:
                raise RuntimeError(f"执行前复核台账失败：{live_err}")

            # Step A: Backfill legacy ZIP records to applied_ledger.jsonl FIRST (before deleting any ZIP!)
            to_append_backfill: list[dict[str, Any]] = []
            for item in purgeable_archives:
                if item["backfill_ledger"]:
                    did = item["drop_id"]
                    if did not in live_by_id:
                        to_append_backfill.append(backfill_candidates[did])
            if to_append_backfill:
                merged_bytes = serialize_ledger_entries([*live_entries, *to_append_backfill])
                _atomic_write_bytes(ledger_fp, merged_bytes)
                chk_e, chk_map, chk_err = load_applied_ledger(root, cfg)
                if chk_e is None:
                    raise RuntimeError(f"台账回填后校验失败，已中止删除：{chk_err}")
                for bf in to_append_backfill:
                    if bf["drop_id"] not in chk_map:
                        raise RuntimeError(f"台账回填后缺失 {bf['drop_id']}，已中止删除")
                    backfilled_drop_ids.append(bf["drop_id"])

            # Step B: Delete confirmed purgeable `_已合入/*.zip`
            applied_res_norm = os.path.normcase(str(applied_dir.resolve()))
            for item in purgeable_archives:
                zp: Path = item["_abs"]
                if not zp.exists() or _is_symlink_or_junction(zp):
                    continue
                zp_res = zp.resolve()
                if os.path.normcase(str(zp_res)) == ledger_res_norm:
                    raise RuntimeError("安全拦截：绝不允许删除 applied_ledger.jsonl")
                if os.path.normcase(str(zp_res.parent)) != applied_res_norm:
                    raise RuntimeError(f"安全拦截：归档路径越出 _已合入 目录：{zp}")
                zp.unlink()
                item["deleted"] = True
                deleted_archives.append(item["path"])

            # Step C: Delete confirmed purgeable `_覆盖备份/<drop_id>*`
            if purgeable_backups and backup_root.is_dir():
                bak_res_norm = os.path.normcase(str(backup_root.resolve()))
                for bitem in purgeable_backups:
                    bp: Path = bitem["_abs"]
                    if not bp.exists() or _is_symlink_or_junction(bp):
                        continue
                    bp_res = bp.resolve()
                    if os.path.normcase(str(bp_res)) == ledger_res_norm:
                        raise RuntimeError("安全拦截：绝不允许删除 applied_ledger.jsonl")
                    if os.path.normcase(str(bp_res.parent)) != bak_res_norm:
                        raise RuntimeError(f"安全拦截：备份路径越出 _覆盖备份 目录：{bp}")
                    if bp.is_dir():
                        shutil.rmtree(bp)
                    else:
                        bp.unlink()
                    bitem["deleted"] = True
                    deleted_backups.append(bitem["path"])
        except Exception as exc:
            print(f"❌ purge 执行失败：{exc}", file=sys.stderr)
            return 1
        finally:
            _release_status_lock(held_lock)

    # Strip internal Path objects for JSON output
    purgeable_out = [
        {k: v for k, v in item.items() if not k.startswith("_")}
        for item in (*purgeable_archives, *purgeable_backups)
    ]
    payload: dict[str, Any] = {
        "mode": "apply" if do_apply else "dry_run",
        "project_root": str(root),
        "cloud_drop_dir": cfg.cloud_drop_dir,
        "ledger_path": f"{cfg.cloud_drop_dir}/{LEDGER_FILENAME}",
        "ledger_preserved": True,
        "requested_cards": requested_cards,
        "closed_only": closed_only,
        "purgeable": purgeable_out,
        "skipped_protected": skipped_protected,
        "backfilled_drop_ids": backfilled_drop_ids,
        "deleted_archives": deleted_archives,
        "deleted_backups": deleted_backups,
        "summary": {
            "purgeable_archives": len(purgeable_archives),
            "purgeable_backups": len(purgeable_backups),
            "backfill_needed": sum(1 for x in purgeable_archives if x["backfill_ledger"]),
            "backfilled_count": len(backfilled_drop_ids),
            "deleted_archive_count": len(deleted_archives),
            "deleted_backup_count": len(deleted_backups),
            "skipped_protected_count": len(skipped_protected),
        },
    }

    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        tag = "[APPLY]" if do_apply else "[DRY-RUN]"
        print(
            f"=== 收口卸重清理 {tag} | 目录：{cfg.cloud_drop_dir}/"
            f"（可删原包 {len(purgeable_archives)} 个，可删关联备份 {len(purgeable_backups)} 项，"
            f"跳过保护 {len(skipped_protected)} 项；永久保留 {LEDGER_FILENAME}） ==="
        )
        for item in purgeable_archives:
            bf_tag = " [backfill_ledger=true]" if item["backfill_ledger"] else ""
            act_lbl = "已删除" if item["deleted"] else "待删"
            print(f"- [{act_lbl}] `{item['path']}`（{item['card']} {item['card_state']} | {item['drop_id']} | {item['size']}B）{bf_tag}")
        for bitem in purgeable_backups:
            act_lbl = "已删除" if bitem["deleted"] else "待删"
            print(f"- [{act_lbl}关联备份] `{bitem['path']}`（{bitem['card']} | {bitem['drop_id']}）")
        for sk in skipped_protected:
            loc = f"`{sk['path']}` " if sk.get("path") else ""
            print(f"- [skipped_protected] {loc}{sk.get('card') or ''}：{sk['reason']}")
        if not purgeable_archives and not purgeable_backups and not skipped_protected:
            print("未发现需清理的已收口投递原包或关联覆盖备份。")
        if not do_apply and (purgeable_archives or purgeable_backups):
            print("提示：以上为只读预览，确认无误请追加 --apply 执行清理。")

    return 1 if explicit_card_rejected else 0


# =====================================================================
# Subcommand 5: `inbox` (Read-Only Global Cloud Inbox Scanner)
# =====================================================================


def _resolve_inbox_dir(args: argparse.Namespace) -> tuple[Optional[Path], str, str]:
    """Resolve global cloud inbox directory strictly in priority order:
    --inbox > MAP_CLOUD_INBOX > handoff_config.json(cloud_inbox_dir).
    Returns (inbox_path, source_label, error_msg)."""
    cli_val = getattr(args, "inbox", None)
    env_val = os.environ.get(INBOX_ENV_VAR, "")
    base_root = Path(getattr(args, "path", ".") or ".").expanduser().resolve()
    cfg = hl.load_handoff_config(base_root) if base_root.is_dir() else hl.HandoffConfig()

    chosen_raw = ""
    source = ""
    if cli_val is not None:
        chosen_raw = str(cli_val)
        source = "cli"
        if not chosen_raw.strip():
            return None, source, "命令行参数 --inbox 不能为空白路径"
    elif env_val != "":
        chosen_raw = env_val
        source = f"env:{INBOX_ENV_VAR}"
        if not chosen_raw.strip():
            return None, source, f"环境变量 {INBOX_ENV_VAR} 不能为空白路径"
    elif cfg.cloud_inbox_dir:
        chosen_raw = cfg.cloud_inbox_dir
        source = hl.CONFIG_FILENAME
    else:
        for w in cfg.warnings:
            print(f"提示：{w}", file=sys.stderr)

    if not chosen_raw:
        return (
            None,
            "",
            (
                "未定位到全局云盘收件箱目录。请按优先级任选其一配置：\n"
                "  1) 命令行传参：--inbox <收件箱目录>\n"
                f"  2) 环境变量：{INBOX_ENV_VAR}=<收件箱目录>\n"
                f"  3) 项目根 {hl.CONFIG_FILENAME} 中设置 \"cloud_inbox_dir\": \"<收件箱目录>\""
            ),
        )

    cleaned, val_err = hl._validate_cloud_inbox_path(chosen_raw)
    if cleaned is None or not cleaned:
        return None, source, f"收件箱路径无效（来源 {source}：{val_err or '空路径'}）"

    raw_p = Path(cleaned).expanduser()
    cand = raw_p if raw_p.is_absolute() else (base_root / raw_p)
    if _is_symlink_or_junction(cand):
        return None, source, f"安全拦截：收件箱目录为符号链接或目录联接：{cand}"
    if not cand.exists() or not cand.is_dir():
        return None, source, f"收件箱目录不存在或不是目录（来源 {source}）：{cand}"
    return cand.resolve(), source, ""


def _inspect_inbox_zip_readonly(
    zp: Path,
    inbox_res: Path,
    project_name: str,
    date_dir: str,
) -> dict[str, Any]:
    rel_p = zp.relative_to(inbox_res).as_posix()
    base_item: dict[str, Any] = {
        "file": zp.name,
        "rel_path": rel_p,
        "project": project_name,
        "date_dir": date_dir,
        "size": 0,
        "valid": False,
        "status": "INVALID",
        "drop_id": "",
        "created_at": "",
        "scope_anchor": "",
        "card": "",
        "role": "",
        "tool": "",
        "model": "",
        "family": "",
        "deliverables_count": 0,
        "has_status_append": False,
        "note": "",
        "error": "",
    }
    if _is_symlink_or_junction(zp):
        base_item["error"] = "安全拦截：投递包为符号链接或目录联接"
        return base_item
    try:
        base_item["size"] = zp.stat().st_size
    except OSError as exc:
        base_item["error"] = f"无法读取文件信息：{exc}"
        return base_item

    try:
        with zipfile.ZipFile(zp, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_MEMBERS:
                base_item["error"] = f"ZIP 条目数超限（{len(infos)} > {MAX_ZIP_MEMBERS}）"
                return base_item
            total_u = sum(max(0, zi.file_size) for zi in infos)
            if total_u > MAX_UNCOMPRESSED_BYTES:
                base_item["error"] = "ZIP 解压大小超过 256MB 安全上限"
                return base_item
            names = {zi.filename for zi in infos}
            if MANIFEST_NAME not in names:
                base_item["error"] = f"缺少 {MANIFEST_NAME}"
                return base_item
            m_info = zf.getinfo(MANIFEST_NAME)
            if m_info.file_size > 10 * 1024 * 1024:
                base_item["error"] = f"{MANIFEST_NAME} 体积超过 10MB 安全上限"
                return base_item
            manifest = _strict_json_loads(zf.read(MANIFEST_NAME).decode("utf-8-sig"))
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError, ValueError, json.JSONDecodeError, RuntimeError, zlib.error) as exc:
        base_item["error"] = f"ZIP 或清单损坏：{exc}"
        return base_item

    if not isinstance(manifest, dict) or manifest.get("tool") != "multi-agent-project/cloud_drop":
        base_item["error"] = f"{MANIFEST_NAME} 非合法 cloud_drop 清单"
        return base_item
    did = manifest.get("drop_id")
    if not isinstance(did, str) or not _SAFE_DROP_ID_RE.fullmatch(did) or ".." in did:
        base_item["error"] = f"drop_id 非法：{did!r}"
        return base_item
    actor = manifest.get("actor")
    if not isinstance(actor, dict):
        base_item["error"] = "清单 actor 缺失或非对象"
        return base_item
    role = str(actor.get("role") or "").strip()
    tool = str(actor.get("tool") or "").strip()
    model = str(actor.get("model") or "").strip()
    family = str(actor.get("family") or "").strip()
    if role not in VALID_ROLES or not tool or not model or not family:
        base_item["error"] = "清单 actor 必填字段不完整"
        return base_item
    cp = manifest.get("card_patch")
    card_id = str(cp.get("card_id") or "").strip() if isinstance(cp, dict) else ""
    delivs = manifest.get("deliverables")
    deliv_cnt = len(delivs) if isinstance(delivs, dict) else 0

    base_item.update({
        "valid": True,
        "status": "PENDING",
        "drop_id": did,
        "created_at": str(manifest.get("created_at") or "").strip(),
        "scope_anchor": str(manifest.get("scope_anchor") or "").strip(),
        "card": card_id,
        "role": role,
        "tool": tool,
        "model": model,
        "family": family,
        "deliverables_count": deliv_cnt,
        "has_status_append": bool(manifest.get("has_status_append")),
        "note": str(manifest.get("note") or "").strip(),
        "error": "",
    })
    return base_item


def cmd_inbox(args: argparse.Namespace) -> int:
    inbox_res, source, err = _resolve_inbox_dir(args)
    if inbox_res is None:
        print(f"错误：{err}", file=sys.stderr)
        return 2

    all_items: list[dict[str, Any]] = []
    projects_map: dict[str, dict[str, Any]] = {}

    def _ensure_proj(pname: str) -> dict[str, Any]:
        if pname not in projects_map:
            projects_map[pname] = {
                "project": pname,
                "pending_count": 0,
                "invalid_count": 0,
                "date_dirs": [],
                "items": [],
            }
        return projects_map[pname]

    def _record_item(item: dict[str, Any]) -> None:
        all_items.append(item)
        pinfo = _ensure_proj(item["project"])
        pinfo["items"].append(item)
        pinfo["pending_count"] += 1
        if not item["valid"]:
            pinfo["invalid_count"] += 1
        dd = item["date_dir"]
        if dd and dd not in pinfo["date_dirs"]:
            pinfo["date_dirs"].append(dd)

    def _scan_dir(cur_dir: Path, project_name: str, depth: int) -> None:
        if depth > 3:
            return
        for entry in sorted(cur_dir.iterdir(), key=lambda p: p.name.casefold()):
            if entry.name.startswith("."):
                continue
            if _is_symlink_or_junction(entry):
                rel_e = entry.relative_to(inbox_res).as_posix()
                _record_item({
                    "file": entry.name,
                    "rel_path": rel_e,
                    "project": project_name,
                    "date_dir": cur_dir.name if depth >= 1 else "",
                    "size": 0,
                    "valid": False,
                    "status": "INVALID",
                    "drop_id": "",
                    "created_at": "",
                    "scope_anchor": "",
                    "card": "",
                    "role": "",
                    "tool": "",
                    "model": "",
                    "family": "",
                    "deliverables_count": 0,
                    "has_status_append": False,
                    "note": "",
                    "error": "安全拦截：收件箱内含符号链接或目录联接（已跳过）",
                })
                continue
            if entry.is_dir():
                if entry.name in (hl.CLOUD_DROP_APPLIED_SUBDIR, BACKUP_SUBDIR):
                    continue
                if depth == 0:
                    _ensure_proj(entry.name)
                    _scan_dir(entry, entry.name, depth + 1)
                else:
                    _scan_dir(entry, project_name, depth + 1)
            elif entry.is_file() and entry.suffix.lower() == ".zip":
                date_d = cur_dir.name if depth >= 2 else ""
                _record_item(_inspect_inbox_zip_readonly(entry, inbox_res, project_name, date_d))

    _scan_dir(inbox_res, "(root)", 0)

    projects_list = [projects_map[k] for k in sorted(projects_map.keys(), key=str.casefold)]
    valid_cnt = sum(1 for it in all_items if it["valid"])
    invalid_cnt = sum(1 for it in all_items if not it["valid"])
    payload: dict[str, Any] = {
        "inbox_dir": str(inbox_res),
        "source": source,
        "read_only": True,
        "project_count": len(projects_list),
        "total_pending": len(all_items),
        "valid_count": valid_cnt,
        "invalid_count": invalid_cnt,
        "projects": projects_list,
        "items": all_items,
    }

    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        print(
            f"=== 全局云盘收件箱只读扫件 | 目录：{inbox_res}（来源：{source}）"
            f" | 项目 {len(projects_list)} 个，待合入 {len(all_items)} 包"
            f"（有效 {valid_cnt}，异常 {invalid_cnt}） ==="
        )
        if not all_items:
            print("当前收件箱暂无待合入的云端投递包。")
        else:
            for pinfo in projects_list:
                if not pinfo["items"]:
                    continue
                print(f"\n>>> 项目：{pinfo['project']}（待合入 {pinfo['pending_count']} 包）")
                for it in pinfo["items"]:
                    dd_tag = f"[{it['date_dir']}] " if it["date_dir"] else ""
                    if it["valid"]:
                        c_tag = f"[{it['card']}] " if it["card"] else ""
                        anc_tag = f" | 锚点={it['scope_anchor']}" if it["scope_anchor"] else ""
                        print(
                            f"- 📦 {dd_tag}`{it['file']}` — {c_tag}{it['role']}"
                            f"（{it['tool']} / {it['model']} / {it['family']}）{anc_tag}（{it['size']}B）"
                        )
                    else:
                        print(f"- ❌ {dd_tag}`{it['rel_path']}` — INVALID：{it['error']}")
                for dd in pinfo["date_dirs"]:
                    if pinfo["project"] != "(root)":
                        print(f"    提示合入命令：python scripts/cloud_drop.py apply <项目根> --drop \"{inbox_res / pinfo['project'] / dd}\"")

    return 1 if invalid_cnt > 0 else 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="云端沙箱（Gemini Web 任务模式）与本地 Google Drive 同步目录投递打包、合入、收口卸重与全局扫件工具"
    )
    parser.add_argument("--version", "-V", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    p_pack = sub.add_parser("pack", help="在云端沙箱将本轮交付物、卡面进度回写与 STATUS 追加段打为单包 .zip")
    p_pack.add_argument("root", nargs="?", default=".", help="云端沙箱镜像的项目或线级根目录")
    p_pack.add_argument("-o", "--output", required=True, help="输出的 .zip 文件路径或目标目录")
    p_pack.add_argument("--role", choices=VALID_ROLES, required=True, help="本轮角色（executor / reviewer / controller）")
    p_pack.add_argument("--tool", default="Gemini Web", help="工具名称（默认 Gemini Web）")
    p_pack.add_argument("--model", required=True, help="实际模型名称（如 Gemini Carbon / Gemini Neon）")
    p_pack.add_argument("--family", default="Google", help="模型家族（默认 Google）")
    p_pack.add_argument("--card", help="要回写进度节的任务卡编号或相对路径（如 T12）")
    p_pack.add_argument("--expect-state", help="期望的前置状态符号（省略则取当前沙箱基线卡状态）")
    p_pack.add_argument("--new-state", help="更新后的目标状态（如 🟡待复核 / 🔵待收口）")
    p_pack.add_argument("--role-line", help="写入任务卡进度回写节的单行记录（≤400 字）")
    p_pack.add_argument("--base-card", help="若已在沙箱就地修改了任务卡进度回写，传入修改前的原卡路径做零越界校验")
    p_pack.add_argument("--status-append", help="仅含本轮新增交接段（四节 ≤800 字）的 Markdown 文件路径")
    p_pack.add_argument("--deliverable", action="append", default=[], help="要随包投递的新交付物相对路径（可多次传入）")
    p_pack.add_argument(
        "--controlled-update",
        action="append",
        default=[],
        help="仅主控可用：<相对路径>=<修改前基线文件路径>，带基线哈希乐观锁更新已有文档",
    )
    p_pack.add_argument("--note", default="", help="可选的一句话投递说明")
    p_pack.add_argument("--today", help="YYYY-MM-DD（测试覆盖日期用）")

    p_st = sub.add_parser("status", aliases=["list"], help="查看待合入的云端投递包并执行只读冲突预检")
    p_st.add_argument("path", nargs="?", default=".", help="项目或线级根目录（默认当前目录）")
    p_st.add_argument("--drop", action="append", default=[], help="指定单个投递包或外部固定投递箱目录（可多次传入）")
    p_st.add_argument("--all-lines", action="store_true", help="多线课题根模式：一次查看全部子线的云端投递箱")
    p_st.add_argument("--json", action="store_true", help="以 JSON 输出预检详情")
    p_st.add_argument("--today", help="YYYY-MM-DD（测试覆盖日期用）")

    p_ap = sub.add_parser("apply", help="两阶段预检并合入待处理的云端投递包（冲突即停，失败尝试回滚并报告未恢复路径；成功后搬入 _已合入/ 并写入台账）")
    p_ap.add_argument("path", nargs="?", default=".", help="项目或线级根目录（默认当前目录）")
    p_ap.add_argument("--drop", action="append", default=[], help="指定单个投递包或外部收件箱日期目录（可多次传入，合入后搬入项目 _已合入/ 并自动清理外部空 YYYY-MM-DD 目录）")
    p_ap.add_argument("--dry-run", action="store_true", help="只预检并展示变更项，不写盘")
    p_ap.add_argument("--force", action="store_true", help="允许在自动备份原件的前提下覆盖冲突项")
    p_ap.add_argument("--all-lines", action="store_true", help="多线课题根模式：一次合入全部子线的待处理投递包")
    p_ap.add_argument("--no-sync", action="store_true", help="合入后不自动触发 sync_board.py")
    p_ap.add_argument("--no-archive", action="store_true", help="逃生开关：合入后保留原投递包不搬移（与 --keep-zip 等效）")
    p_ap.add_argument("--keep-zip", action="store_true", help="逃生开关：合入后保留原投递包不搬移（与 --no-archive 等效）")
    p_ap.add_argument("--archive-external", action="store_true", help="向后兼容参数（现默认统一搬入项目 _已合入/）")
    p_ap.add_argument("--today", help="YYYY-MM-DD（测试覆盖日期用）")

    p_pg = sub.add_parser("purge", help="收口后清理已收口/作废卡的 _已合入/ 原包与关联覆盖备份，永久保留 applied_ledger.jsonl")
    p_pg.add_argument("path", nargs="?", default=".", help="项目或线级根目录（默认当前目录）")
    p_pg.add_argument("--card", action="append", default=[], help="指定要清理的已收口/作废卡号（可多次传入，在办卡将被硬拒）")
    p_pg.add_argument("--closed", action="store_true", help="扫描并清理全部已确认 ✅已收口 / 🗄️作废 卡的归档原包与关联备份")
    p_pg.add_argument("--dry-run", action="store_true", help="只读预览（默认即为只读预览）")
    p_pg.add_argument("--apply", action="store_true", help="显式确认执行删除（老包先自动回填台账再删原包）")
    p_pg.add_argument("--json", action="store_true", help="以 JSON 输出预览或清理详情")

    p_in = sub.add_parser("inbox", help="只读全局扫描云盘收件箱内全部项目的待合入投递包（绝不跨项目写盘）")
    p_in.add_argument("path", nargs="?", default=".", help="可选：用于读取 handoff_config.json 中 cloud_inbox_dir 的项目根目录（默认当前目录）")
    p_in.add_argument("--inbox", default=None, help="显式指定收件箱根目录（优先级高于 MAP_CLOUD_INBOX 与 handoff_config.json）")
    p_in.add_argument("--json", action="store_true", help="以 JSON 输出扫件结果")

    args = parser.parse_args(argv)
    if args.cmd == "pack":
        return cmd_pack(args)
    if args.cmd in ("status", "list"):
        return cmd_status(args)
    if args.cmd == "apply":
        return cmd_apply(args)
    if args.cmd == "purge":
        return cmd_purge(args)
    if args.cmd == "inbox":
        return cmd_inbox(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
