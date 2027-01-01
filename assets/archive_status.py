#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""archive_status.py — 一键归档 STATUS.md 旧交接段、AGENTS.md §3 旧快照、§3.5 决策表与旧已收口任务卡（multi-agent-project 配套）

用法：
    python scripts/archive_status.py                      # 按双阈保留 STATUS 最近 5 段且 ≤15KB（保底 ≥2 段）、AGENTS §3 最近 5 条
    python scripts/archive_status.py PATH --keep 5 --max-bytes 15000 --min-keep 2  # 显式指定双阈与保底段数（--max-bytes 0 关闭字节阈值）
    python scripts/archive_status.py PATH --archive-decisions  # 一并归档 AGENTS §3.5 中 SUPERSEDED 旧行
    python scripts/archive_status.py PATH --archive-cards [--keep-closed 15]  # 归档旧已收口/作废任务卡并重建归档索引
    python scripts/archive_status.py PATH --split-decisions [--decisions-per-volume 50]  # 按卷拆分决策登记表并生成活跃索引
    python scripts/archive_status.py PATH --dry-run       # 只预览不写盘
    python scripts/archive_status.py --version            # 查看脚本版本号

行为：
  - STATUS.md：采用「段数（--keep，默认 5）+ UTF-8 字节（--max-bytes，默认 15000，0 关闭）」双阈无损滑动窗口：
    先按时间序保留最近 N 段并钉住关联未收口在用卡的历史段；若预计组装后的 STATUS.md 仍超过 --max-bytes，
    则从旧到新继续迁出非钉住段，直至体积达标或归档后保留总段数（含钉住段）触及 --min-keep（默认 2，且夹紧 ≤ --keep）即停。
    旧段原样移到 文档/STATUS_归档_至<日期>.md（同日归档文件已存在则追加），并在入口头部留一行 `>` 引用，全程原子写盘并按非空行 Counter 精确守恒。
    并发与容错：与 `cloud_drop.py apply` 共用内核级进程退出自动释放协同锁覆盖读取、组装、校验与提交（进程强退自动释放无死锁），
    写归档与替换 `STATUS.md` 均设事务日志并严格按磁盘两份文件实际 SHA-256 裁定提交、有条件回退或保留日志待恢复（防中断丢段或半写重试重复追加）；
    对绕过协同锁的外部非协作写入，先写完刷盘并关闭 `STATUS.md` 临时文件，再在 `os.replace` 前紧贴复验源快照未变（遇变更立即删临时文件并按双指纹回退归档），
    但因操作系统不提供“比较源文件内容并原子替换”的单一系统调用，最终比较与 `os.replace` 间的极短窗口仍存在系统限制，受控写者均应共用协同锁。
    （交接标题仅支持 `##` 或 `###`，`####` 及更深标题不算；须含 `Handoff`/`交接`，或以日期 / `T<卡号>+日期` 开头；
     “交回说明”等不算交接；日期支持 YYYY-MM-DD、YYYY/MM/DD、YYYY.MM.DD、YYYY年MM月DD日。）
  - AGENTS.md：§3 可归档快照条数 > --agents-keep（默认 5）时，保留最近 M 条（保留“阻塞”与 `→` 指针行），
    其余原样移到 文档/AGENTS_归档_至<日期>.md，并在 §3 留一行 `>` 引用。
    加 `--archive-decisions` 时，将 §3.5 表内状态为 `SUPERSEDED` 的旧行原样迁至 `文档/决策记录/决策登记表_已取代归档_至<日期>.md` 并留 `>` 引用（`ACTIVE` 行原样保留；完整长表仍可按规矩迁至 `文档/决策记录/决策登记表_全文.md`）。
  - `--archive-cards`：只移动卡面状态明确为已收口/作废（✅/🗄️）且超出 `--keep-closed`（默认 15）的旧卡至 `archived_cards_dir`，
    永不移动在用/暂缓/未解析卡，永不静默覆盖同名归档文件，并重建 `归档索引.md`。
  - `--split-decisions`：优先从 `<docs_dir>/决策记录/决策登记表_全文.md`（存在且有有效决策行时）拆分，
    否则从 `AGENTS.md` §3.5 按 `--decisions-per-volume`（默认 50）分卷并生成 `决策登记表_活跃索引.md`，
    源为 `AGENTS.md` 时顺带将 §3.5 精简为分卷目录表与活跃索引指针。
  - 换行符保持：写回原文件时保持原文件的 LF 或 CRLF；新建归档文件的换行符与对应源文件（默认 STATUS.md）一致。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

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
    from handoff_lib import parse_status  # noqa: F401
except ImportError as _exc:
    if isinstance(_exc, ModuleNotFoundError) and getattr(_exc, "name", None) == "handoff_lib":
        print("错误：未找到 handoff_lib.py，请把 handoff_lib.py 一起复制到同一目录。", file=sys.stderr)
        raise SystemExit(2)
    raise


def upsert_quote_ref(lines: list[str], marker: str, default_prefix: str, ref_rel: str) -> list[str]:
    ref_token = f"`{ref_rel}`"
    out = list(lines)
    for i, ln in enumerate(out):
        if ln.lstrip().startswith(">") and marker in ln:
            if ref_token in ln:
                return out
            stripped = ln.rstrip()
            if stripped.endswith("。"):
                out[i] = stripped[:-1] + f"、{ref_token}。"
            else:
                out[i] = stripped + f"、{ref_token}"
            return out
    while out and not out[-1].strip():
        out.pop()
    if out:
        out.append("")
    out.append(f"> {default_prefix} {ref_token}。")
    return out


_STATUS_TXN_FILENAME = hl.STATUS_TXN_FILENAME
_STATUS_BAK_FILENAME = hl.STATUS_BAK_FILENAME


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _encode_text_with_eol(text: str, eol: str, *, with_bom: bool = False) -> bytes:
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    out = norm.replace("\n", "\r\n") if eol == "\r\n" else norm
    raw = out.encode("utf-8")
    return (b"\xef\xbb\xbf" + raw) if with_bom else raw


def _prepare_archive_bytes(
    arch_path: Path, header_title: str, header_note: str, body: str, default_eol: str
) -> tuple[Optional[bytes], bytes]:
    """Compute (orig_arch_bytes_or_None, expected_arch_bytes) in memory without writing to disk."""
    chunk = body.strip("\r\n").rstrip() + "\n"
    if arch_path.is_file():
        orig_bytes = arch_path.read_bytes()
        if len(orig_bytes) > 0:
            arch_eol = hl.detect_eol(orig_bytes)
            has_bom = orig_bytes.startswith(b"\xef\xbb\xbf")
            existing = orig_bytes.decode("utf-8-sig").rstrip()
            return orig_bytes, _encode_text_with_eol(existing + "\n\n" + chunk, arch_eol, with_bom=has_bom)
        header = f"# {header_title}\n\n> {header_note}\n\n"
        return orig_bytes, _encode_text_with_eol(header + chunk, default_eol)
    header = f"# {header_title}\n\n> {header_note}\n\n"
    return None, _encode_text_with_eol(header + chunk, default_eol)


def append_or_create_archive(
    arch_path: Path, header_title: str, header_note: str, body: str, default_eol: str
) -> None:
    arch_path.parent.mkdir(parents=True, exist_ok=True)
    _, expected_bytes = _prepare_archive_bytes(arch_path, header_title, header_note, body, default_eol)
    hl.atomic_write_bytes(arch_path, expected_bytes)


def _safe_unlink(fp: Path) -> None:
    try:
        if fp.exists():
            fp.unlink()
    except OSError:
        pass


def _restore_archive_conditionally(
    arch_path: Path,
    orig_arch_bytes: Optional[bytes],
    expected_arch_bytes: bytes,
) -> tuple[bool, str]:
    """Restore arch_path to its pre-write state ONLY if current disk bytes still match what we wrote; verify read-back."""
    try:
        if not arch_path.is_file():
            if orig_arch_bytes is None:
                return True, ""
            return False, f"归档文件 {arch_path} 在恢复前已不存在，无法确认回滚"
        cur_bytes = arch_path.read_bytes()
        if cur_bytes != expected_arch_bytes:
            if orig_arch_bytes is not None and cur_bytes == orig_arch_bytes:
                return True, ""
            return False, f"归档文件 {arch_path} 已被其他进程改动，未覆盖恢复"
        if orig_arch_bytes is None:
            arch_path.unlink()
            if arch_path.exists():
                return False, f"删除半写归档文件验真失败（仍存在）：{arch_path}"
            return True, ""
        hl.atomic_write_bytes(arch_path, orig_arch_bytes)
        if not arch_path.is_file() or arch_path.read_bytes() != orig_arch_bytes:
            return False, f"恢复原归档文件回读验真失败：{arch_path}"
        return True, ""
    except OSError as exc:
        return False, f"恢复归档文件失败 {arch_path}（{exc}）"


def _reconcile_pending_status_txn(
    root: Path,
    cfg: hl.HandoffConfig,
    status_path: Path,
    *,
    dry_run: bool,
) -> Optional[dict[str, Any]]:
    return hl.reconcile_status_archive_txn(
        root,
        cfg,
        status_path,
        dry_run=dry_run,
        allow_forward_incomplete=True,
    )


def _probe_disk_state(fp: Path) -> tuple[str, Optional[bytes], Optional[str], Optional[str]]:
    """Return ('ok', raw_bytes, sha256, None) | ('missing', None, None, None) | ('error', None, None, err_msg).
    Strictly distinguishes missing files from OSError/PermissionError read failures."""
    try:
        data = fp.read_bytes()
        return "ok", data, _sha256_bytes(data), None
    except FileNotFoundError:
        return "missing", None, None, None
    except OSError as exc:
        return "error", None, None, str(exc)


def _bytes_match_or_clean_append(cur_bytes: Optional[bytes], base_bytes: Optional[bytes]) -> bool:
    if cur_bytes is None or base_bytes is None:
        return False
    if cur_bytes == base_bytes:
        return True
    prefix = base_bytes.rstrip(b"\r\n")
    if not prefix or len(cur_bytes) <= len(prefix):
        return False
    return cur_bytes.startswith(prefix) and cur_bytes[len(prefix) : len(prefix) + 1] in (b"\n", b"\r")


def _handle_commit_exception_by_disk_state(
    exc: BaseException,
    *,
    status_path: Path,
    arch_path: Path,
    txn_path: Path,
    bak_path: Path,
    orig_status_sha: str,
    expected_status_sha: str,
    orig_status_bytes: Optional[bytes] = None,
    expected_status_bytes: Optional[bytes] = None,
    orig_arch_bytes: Optional[bytes],
    orig_arch_sha: Optional[str],
    expected_arch_bytes: Optional[bytes],
    expected_arch_sha: str,
    allow_archive_rollback: bool,
) -> None:
    """Decide commit / rollback / retain-journal strictly from actual on-disk state of BOTH files.
    Never conflates read errors with missing files; only rolls back archive when STATUS.md is proven
    to still contain all original records (exact orig_status_sha or clean pre-commit append onto orig_status_bytes)."""
    st_state, cur_st_bytes, cur_st_sha, st_err = _probe_disk_state(status_path)
    ar_state, _cur_ar_bytes, cur_ar_sha, ar_err = _probe_disk_state(arch_path)

    st_is_exp = st_state == "ok" and cur_st_sha == expected_status_sha
    st_is_post_append = (
        st_state == "ok"
        and not st_is_exp
        and _bytes_match_or_clean_append(cur_st_bytes, expected_status_bytes)
    )
    st_is_orig = st_state == "ok" and cur_st_sha == orig_status_sha
    st_is_pre_append = (
        st_state == "ok"
        and not st_is_orig
        and not st_is_exp
        and not st_is_post_append
        and _bytes_match_or_clean_append(cur_st_bytes, orig_status_bytes)
    )
    ar_is_exp = ar_state == "ok" and cur_ar_sha == expected_arch_sha
    ar_is_orig = (
        (orig_arch_bytes is None and ar_state == "missing")
        or (orig_arch_bytes is not None and ar_state == "ok" and cur_ar_sha == orig_arch_sha)
    )

    # 1. Both files already committed on disk (including post-commit external append) -> NEVER roll back archive!
    if (st_is_exp or st_is_post_append) and ar_is_exp:
        _safe_unlink(txn_path)
        _safe_unlink(bak_path)
        return

    # 2. Positive proof that STATUS.md STILL retains all original records (orig_status_sha or pre-commit append)
    #    while archive reached expected state -> safe to roll back archive conditionally; clean journal ONLY after verified restore!
    if (st_is_orig or st_is_pre_append) and ar_is_exp:
        if allow_archive_rollback and expected_arch_bytes is not None:
            restored, rec_err = _restore_archive_conditionally(arch_path, orig_arch_bytes, expected_arch_bytes)
            if restored:
                _safe_unlink(txn_path)
                _safe_unlink(bak_path)
                return
            if isinstance(exc, Exception):
                raise RuntimeError(
                    f"STATUS.md 归档提交失败（{exc}），且归档文件回滚未完成（{rec_err}）；已保留事务日志供恢复"
                ) from exc
            print(
                f"警告：STATUS.md 归档中断，且归档文件回滚未完成（{rec_err}）；已保留事务日志 {txn_path} 供下次恢复。",
                file=sys.stderr,
            )
            return
        # Rollback disallowed (e.g. forward-complete path without archive backup) -> retain journal for recovery!
        return

    # 3. Positive proof that NEITHER file committed (archive stayed original, not a read error) -> safe to clean journal.
    if (st_is_orig or st_is_pre_append) and ar_is_orig and allow_archive_rollback:
        _safe_unlink(txn_path)
        _safe_unlink(bak_path)
        return

    # 4. Read error or arbitrary unknown disk state -> NEVER roll back archive & RETAIN journal/backup fail-closed!
    detail_parts: list[str] = []
    if st_state == "error":
        detail_parts.append(f"STATUS.md 不可读（{st_err}）")
    elif st_state == "ok" and not (st_is_orig or st_is_pre_append or st_is_exp or st_is_post_append):
        detail_parts.append("STATUS.md 处于未知修改状态")
    if ar_state == "error":
        detail_parts.append(f"归档文件不可读（{ar_err}）")
    detail_note = "；".join(detail_parts) or "磁盘状态无法确认"
    if isinstance(exc, Exception):
        raise RuntimeError(
            f"STATUS.md 归档提交失败（{exc}），且{detail_note}；为防丢失历史已保留双文件与事务日志 {txn_path} 供恢复"
        ) from exc
    print(
        f"警告：STATUS.md 归档中断且{detail_note}；为防丢失历史未回退归档并保留事务日志 {txn_path} 供下次恢复。",
        file=sys.stderr,
    )


def _gap_has_h2_heading(gap_text: str) -> bool:
    if not gap_text:
        return False
    gdoc = hl.parse_markdown(gap_text)
    return any(b.kind == "heading" and b.level == 2 for b in gdoc.blocks)


def _assign_gaps_uniquely(
    blocks: list[str],
    gaps: list[str],
    kept_set: set[int],
) -> tuple[dict[int, list[str]], dict[int, list[str]]]:
    """Assign each non-empty inter-block gap to AT MOST ONE side (kept OR archive), preventing H2+H3 container duplication."""
    total = len(blocks)
    kept_prefix: dict[int, list[str]] = {}
    arch_prefix: dict[int, list[str]] = {}
    for i in range(total):
        g = gaps[i]
        if not g:
            continue
        if blocks[i].startswith("### ") and _gap_has_h2_heading(g):
            # Find all contiguous H3 handoff blocks belonging to this H2 container
            group = [i]
            j = i + 1
            while j < total and blocks[j].startswith("### "):
                if gaps[j] and _gap_has_h2_heading(gaps[j]):
                    break
                group.append(j)
                j += 1
            kept_in_group = [idx for idx in group if idx in kept_set]
            if kept_in_group:
                # Keep the container heading + prose ONCE in active STATUS.md above its earliest kept H3 block
                kept_prefix.setdefault(kept_in_group[0], []).append(g)
            else:
                # Entire H2 container group moved to archive -> place container ONCE in archive
                arch_prefix.setdefault(group[0], []).append(g)
        else:
            if i in kept_set:
                kept_prefix.setdefault(i, []).append(g)
            else:
                arch_prefix.setdefault(i, []).append(g)
    return kept_prefix, arch_prefix


def _plan_status_chrono_order(
    blocks: list[str],
    today: date,
) -> tuple[Optional[list[int]], list[Optional[date]], bool, bool, Optional[str]]:
    """Build oldest-to-newest block index order from recognizable dates without breaking original order on output.
    Returns (chrono_order_or_None, block_dates, is_mixed_dates, tie_ambiguous, stop_reason_or_None)."""
    total = len(blocks)
    block_dates = [hl.block_latest_date(b, today) for b in blocks]
    dated = [(i, d) for i, d in enumerate(block_dates) if d is not None]
    inc_pairs = 0
    dec_pairs = 0
    for (_, d1), (_, d2) in zip(dated, dated[1:]):
        if d2 > d1:
            inc_pairs += 1
        elif d2 < d1:
            dec_pairs += 1

    is_mixed = inc_pairs > 0 and dec_pairs > 0
    if len(dated) < total:
        # Undated blocks present:
        if total > 1 and (len(dated) <= 1 or is_mixed or (inc_pairs == 0 and dec_pairs == 0)):
            return (
                None,
                block_dates,
                is_mixed,
                True,
                "部分或全部交接段缺少可识别日期且文档顺序方向不明（无法安全判断新旧次序），已停止归档；请补齐日期或整理顺序后重试。",
            )
        # Strictly monotonic dated blocks with an occasional undated block -> follow monotonic document direction
        reverse_chrono = dec_pairs > 0 and inc_pairs == 0
        order = list(range(total - 1, -1, -1)) if reverse_chrono else list(range(total))
        return order, block_dates, False, False, None

    # All blocks have recognizable dates
    if dec_pairs > 0 and inc_pairs == 0:
        # Monotonic newest-first
        return list(range(total - 1, -1, -1)), block_dates, False, False, None
    if inc_pairs >= 0 and dec_pairs == 0:
        # Monotonic oldest-first or all same date (standard append-only)
        return list(range(total)), block_dates, False, False, None

    # Mixed (non-monotonic) dates with every block dated: sort stably by date oldest -> newest
    tie_reverse = dec_pairs > inc_pairs
    tie_ambiguous = inc_pairs == dec_pairs
    order = sorted(
        range(total),
        key=lambda i: (block_dates[i] or date.min, -i if tie_reverse else i),
    )
    return order, block_dates, True, tie_ambiguous, None


def _verify_line_conservation(
    preamble: list[str],
    new_pre: list[str],
    blocks: list[str],
    gaps: list[str],
    post_str: str,
    k_chunks: list[str],
    a_chunks: list[str],
    rel_arch: str,
) -> None:
    """Fail-closed exact Counter check: every non-empty body line must appear the exact same number of times
    across (kept + archived), and preamble may only add or update at most one archive `>` reference line."""
    orig_body = Counter(
        ln.strip()
        for part in (*blocks, *(g for g in gaps if g), post_str)
        if part
        for ln in part.splitlines()
        if ln.strip()
    )
    new_body = Counter(
        ln.strip()
        for part in (*k_chunks, *a_chunks, post_str)
        if part
        for ln in part.splitlines()
        if ln.strip()
    )
    if orig_body != new_body:
        extra = dict(new_body - orig_body)
        missing = dict(orig_body - new_body)
        raise RuntimeError(
            f"归档非空行守恒校验失败（新增异常行={len(extra)}，缺失异常行={len(missing)}），已中止写盘以防复制或丢行"
        )

    pre_orig = Counter(ln.strip() for ln in preamble if ln.strip())
    pre_new = Counter(ln.strip() for ln in new_pre if ln.strip())
    if pre_orig != pre_new:
        added_pre = list((pre_new - pre_orig).elements())
        removed_pre = list((pre_orig - pre_new).elements())
        ref_token = f"`{rel_arch}`"
        valid_insert = len(added_pre) == 1 and not removed_pre and ref_token in added_pre[0] and added_pre[0].startswith(">")
        valid_update = (
            len(added_pre) == 1
            and len(removed_pre) == 1
            and added_pre[0].startswith(">")
            and removed_pre[0].startswith(">")
            and "STATUS_归档_" in removed_pre[0]
            and ref_token in added_pre[0]
        )
        if not (valid_insert or valid_update):
            raise RuntimeError("归档头部引用守恒校验失败，已中止写盘")


def _archive_status_file_impl(
    root: Path,
    cfg: hl.HandoffConfig,
    keep: Optional[int],
    today: date,
    dry_run: bool,
    *,
    max_bytes: Optional[int],
    min_keep: Optional[int],
) -> Optional[str]:
    status_path = root / "STATUS.md"
    if not status_path.is_file():
        print("STATUS.md：不存在，跳过。")
        return None

    pending_forward_txn = _reconcile_pending_status_txn(root, cfg, status_path, dry_run=dry_run)

    eff_keep = max(1, keep if keep is not None else cfg.status_keep_blocks)
    eff_max_bytes = max(0, max_bytes if max_bytes is not None else cfg.status_max_bytes)
    eff_min_keep = max(1, min(min_keep if min_keep is not None else cfg.status_min_keep_blocks, eff_keep))

    orig_status_bytes = status_path.read_bytes()
    status_eol = hl.detect_eol(orig_status_bytes)
    status_has_bom = orig_status_bytes.startswith(b"\xef\xbb\xbf")
    raw = orig_status_bytes.decode("utf-8-sig")
    before_bytes = len(orig_status_bytes)
    sdoc = hl.parse_status_document(raw)
    preamble, blocks, gaps, postamble = sdoc.preamble, sdoc.blocks, sdoc.gaps, sdoc.postamble
    total = len(blocks)
    if total == 0:
        print(f"STATUS.md：共 0 段交接（≤ {eff_keep}），无需归档（{before_bytes}B）。")
        return status_eol

    # Fast no-op before direction check if count <= eff_keep and byte limit does not trigger
    if total <= eff_keep and (eff_max_bytes == 0 or before_bytes <= eff_max_bytes):
        print(f"STATUS.md：共 {total} 段交接（≤ {eff_keep}），无需归档（{before_bytes}B）。")
        return status_eol

    chrono_order, block_dates, is_mixed_dates, tie_ambiguous, stop_reason = _plan_status_chrono_order(blocks, today)
    if chrono_order is None:
        raise RuntimeError(f"STATUS.md：{stop_reason}")

    if total <= eff_keep:
        quota_kept = set(range(total))
        cand_arch: list[int] = []
    else:
        cand_arch = list(chrono_order[: total - eff_keep])
        quota_kept = set(chrono_order[total - eff_keep :])

    active_cids = hl.collect_active_card_ids(root, cfg)
    pinned_all = {
        idx for idx in range(total) if hl.block_mentions_active_card(blocks[idx], active_cids)
    }
    pinned_arch = {idx for idx in cand_arch if idx in pinned_all}
    arch_set = {idx for idx in cand_arch if idx not in pinned_all}
    kept_set = quota_kept | pinned_arch

    post_str = hl.trim_blank_lines(postamble) if postamble else ""

    def _assemble(
        cur_arch: set[int],
    ) -> tuple[list[int], list[int], str, Path, str, list[str], list[str], list[str], str, bytes, int]:
        cur_kept = set(range(total)) - cur_arch
        arch_idx = sorted(cur_arch)
        kept_idx = sorted(cur_kept)
        kept_prefix, arch_prefix = _assign_gaps_uniquely(blocks, gaps, cur_kept)

        a_chunks: list[str] = []
        for ai in arch_idx:
            for g in arch_prefix.get(ai, ()):
                a_chunks.append(g)
            a_chunks.append(blocks[ai])

        k_chunks: list[str] = []
        for ki in kept_idx:
            for g in kept_prefix.get(ki, ()):
                k_chunks.append(g)
            k_chunks.append(blocks[ki])

        a_dates = [
            d
            for ai in arch_idx
            for d in [block_dates[ai]]
            if d is not None
        ]
        a_date_str = max(a_dates).isoformat() if a_dates else today.isoformat()
        rel_a = f"{cfg.docs_dir}/STATUS_归档_至{a_date_str}.md"
        a_path = root / cfg.docs_dir / f"STATUS_归档_至{a_date_str}.md"

        new_pre = upsert_quote_ref(
            preamble,
            marker="STATUS_归档_",
            default_prefix="更早的交接段已归档到",
            ref_rel=rel_a,
        )
        parts = ["\n".join(new_pre).rstrip(), "\n\n".join(k_chunks)]
        if post_str:
            parts.append(post_str)
        new_lf = "\n\n".join(p for p in parts if p) + "\n"
        new_bytes = _encode_text_with_eol(new_lf, status_eol, with_bom=status_has_bom)
        return arch_idx, kept_idx, rel_a, a_path, a_date_str, new_pre, k_chunks, a_chunks, new_lf, new_bytes, len(new_bytes)

    # Fast no-op when count <= eff_keep and byte limit is disabled or already satisfied
    if not arch_set and (eff_max_bytes == 0 or before_bytes <= eff_max_bytes):
        prefix = "[DRY-RUN] " if dry_run else ""
        print(
            f"{prefix}STATUS.md：共 {total} 段交接，保留 {len(kept_set)} 段（因此多留了 {len(pinned_arch)} 段），无需归档（{before_bytes}B）。"
        )
        return status_eol

    # Dual-threshold byte trimming: evict oldest non-pinned blocks by chrono_order until
    # assembled UTF-8 size <= eff_max_bytes or total kept blocks (including pinned) hits eff_min_keep.
    assembled = _assemble(arch_set) if arch_set else None
    cur_bytes = assembled[10] if assembled is not None else before_bytes
    byte_trimmed = 0
    if eff_max_bytes > 0:
        while cur_bytes > eff_max_bytes and len(kept_set) > eff_min_keep:
            movable = [idx for idx in chrono_order if idx in kept_set and idx not in pinned_all]
            if not movable:
                break
            evict_idx = movable[0]
            kept_set.remove(evict_idx)
            arch_set.add(evict_idx)
            byte_trimmed += 1
            assembled = _assemble(arch_set)
            cur_bytes = assembled[10]

    if not arch_set or assembled is None:
        prefix = "[DRY-RUN] " if dry_run else ""
        if eff_max_bytes > 0 and before_bytes > eff_max_bytes:
            if kept_set <= pinned_all:
                reason = f"剩余 {len(kept_set)} 段均关联未收口在用卡被钉住（不强删在办卡记录）"
            else:
                reason = f"已触及保底保留下限 --min-keep {eff_min_keep}（防滚空）"
            print(
                f"{prefix}STATUS.md：共 {total} 段交接（{before_bytes}B > {eff_max_bytes}B），{reason}，无需归档。"
            )
        else:
            print(
                f"{prefix}STATUS.md：共 {total} 段交接，保留 {len(kept_set)} 段（因此多留了 {len(pinned_arch)} 段），无需归档（{before_bytes}B）。"
            )
        return status_eol

    # Guard against unresolvable same-date tie across a mixed-order split boundary
    if is_mixed_dates and tie_ambiguous:
        arch_dates_set = {block_dates[i] for i in arch_set if block_dates[i] is not None}
        unpinned_kept_dates = {block_dates[i] for i in (kept_set - pinned_all) if block_dates[i] is not None}
        overlap_dates = arch_dates_set & unpinned_kept_dates
        if overlap_dates:
            ov = "、".join(sorted(d.isoformat() for d in overlap_dates))
            raise RuntimeError(
                f"STATUS.md：交接段日期混排且切分边界存在同日期（{ov}）方向不明，无法稳定决定保留哪一段，已停止归档；请整理顺序后重试。"
            )

    (
        arch_indices,
        kept_indices,
        rel_arch,
        arch_path,
        arch_date_str,
        new_pre,
        k_chunks,
        a_chunks,
        new_status_lf,
        expected_status_bytes,
        after_bytes,
    ) = assembled

    # Exact non-empty line Counter conservation verification BEFORE touching disk
    _verify_line_conservation(preamble, new_pre, blocks, gaps, post_str, k_chunks, a_chunks, rel_arch)

    extra_kept = len(pinned_arch)
    extra_note = f"（因此多留了 {extra_kept} 段）" if extra_kept else ""
    byte_note = f"（含字节阈值额外迁出 {byte_trimmed} 段）" if byte_trimmed else ""
    over_tail = ""
    if eff_max_bytes > 0 and after_bytes > eff_max_bytes:
        if set(kept_indices) <= pinned_all:
            over_tail = f"（注意：因关联未收口在用卡的钉住段较多，归档后仍 {after_bytes}B > {eff_max_bytes}B，未强删在办卡记录）"
        else:
            over_tail = f"（注意：已触及保底保留下限 --min-keep {eff_min_keep}，归档后仍 {after_bytes}B > {eff_max_bytes}B）"
    elif after_bytes > 40_000:
        over_tail = "（注意：仍 >40KB，可调小 --keep 或设置 --max-bytes）"

    if dry_run:
        print(
            f"[DRY-RUN] STATUS.md：将归档 {len(arch_indices)} 段{byte_note} → {rel_arch}，保留 {len(kept_indices)} 段{extra_note}；"
            f"体积 {before_bytes}B → {after_bytes}B{over_tail}。"
        )
        return status_eol

    # Prepare target archive bytes & journal paths while holding shared workspace status lock
    docs_root = root / cfg.docs_dir
    txn_path = docs_root / _STATUS_TXN_FILENAME
    bak_path = docs_root / _STATUS_BAK_FILENAME

    orig_status_sha = _sha256_bytes(orig_status_bytes)
    expected_status_sha = _sha256_bytes(expected_status_bytes)

    def _assert_status_unchanged_before_replace() -> None:
        if not status_path.is_file() or status_path.read_bytes() != orig_status_bytes:
            raise RuntimeError("检测到 STATUS.md 在归档提交窗口内被外部进程修改，已中止并回滚归档文件")

    if pending_forward_txn is not None:
        # Forward-complete an interrupted identical migration whose archive backup was missing
        if (
            pending_forward_txn.get("arch_rel") != rel_arch
            or pending_forward_txn.get("expected_status_sha256") != expected_status_sha
        ):
            raise RuntimeError(
                f"检测到未完成的旧归档事务（{txn_path}）且与本次参数不匹配（目标归档或结果指纹不同），已中止以防重复追加"
            )
        fwd_exp_arch_sha = str(pending_forward_txn.get("expected_arch_sha256", ""))
        try:
            hl.atomic_write_bytes(
                status_path,
                expected_status_bytes,
                pre_replace_check=_assert_status_unchanged_before_replace,
            )
        except BaseException as exc:
            _handle_commit_exception_by_disk_state(
                exc,
                status_path=status_path,
                arch_path=arch_path,
                txn_path=txn_path,
                bak_path=bak_path,
                orig_status_sha=orig_status_sha,
                expected_status_sha=expected_status_sha,
                orig_status_bytes=orig_status_bytes,
                expected_status_bytes=expected_status_bytes,
                orig_arch_bytes=None,
                orig_arch_sha=pending_forward_txn.get("orig_arch_sha256"),
                expected_arch_bytes=None,
                expected_arch_sha=fwd_exp_arch_sha,
                allow_archive_rollback=False,
            )
            raise
        _safe_unlink(txn_path)
        _safe_unlink(bak_path)
        print(
            f"STATUS.md：已恢复并完成上次中断归档（{len(arch_indices)} 段{byte_note} → {rel_arch}），保留 {len(kept_indices)} 段{extra_note}；"
            f"体积 {before_bytes}B → {after_bytes}B{over_tail}。"
        )
        return status_eol

    orig_arch_bytes, expected_arch_bytes = _prepare_archive_bytes(
        arch_path,
        header_title=f"STATUS 归档（原样迁出，至 {arch_date_str}）",
        header_note="自 `STATUS.md` 原样移出的旧交接段，只作历史查阅；当前状态以 `AGENTS.md` §3 与 `STATUS.md` 为准。",
        body="\n\n".join(a_chunks),
        default_eol=status_eol,
    )
    orig_arch_sha = _sha256_bytes(orig_arch_bytes) if orig_arch_bytes is not None else None
    expected_arch_sha = _sha256_bytes(expected_arch_bytes)

    # Guard against non-cooperative external modification BEFORE writing any file
    if not status_path.is_file() or status_path.read_bytes() != orig_status_bytes:
        raise RuntimeError("检测到 STATUS.md 在归档准备期间被外部进程修改，已中止归档（未写入任何文件）")

    arch_path.parent.mkdir(parents=True, exist_ok=True)
    if orig_arch_bytes is not None:
        hl.atomic_write_bytes(bak_path, orig_arch_bytes)
    exp_st_stripped = expected_status_bytes.rstrip(b"\r\n")
    txn_payload = {
        "version": 1,
        "status_rel": "STATUS.md",
        "arch_rel": rel_arch,
        "orig_status_sha256": orig_status_sha,
        "expected_status_sha256": expected_status_sha,
        "expected_status_stripped_len": len(exp_st_stripped),
        "expected_status_stripped_sha256": _sha256_bytes(exp_st_stripped),
        "orig_arch_existed": orig_arch_bytes is not None,
        "orig_arch_sha256": orig_arch_sha,
        "expected_arch_sha256": expected_arch_sha,
    }
    hl.atomic_write_bytes(txn_path, (json.dumps(txn_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    try:
        hl.atomic_write_bytes(arch_path, expected_arch_bytes)
        # Prepare & fsync temp file FIRST, then re-verify STATUS.md immediately before os.replace()
        hl.atomic_write_bytes(
            status_path,
            expected_status_bytes,
            pre_replace_check=_assert_status_unchanged_before_replace,
        )
    except BaseException as exc:
        _handle_commit_exception_by_disk_state(
            exc,
            status_path=status_path,
            arch_path=arch_path,
            txn_path=txn_path,
            bak_path=bak_path,
            orig_status_sha=orig_status_sha,
            expected_status_sha=expected_status_sha,
            orig_status_bytes=orig_status_bytes,
            expected_status_bytes=expected_status_bytes,
            orig_arch_bytes=orig_arch_bytes,
            orig_arch_sha=orig_arch_sha,
            expected_arch_bytes=expected_arch_bytes,
            expected_arch_sha=expected_arch_sha,
            allow_archive_rollback=True,
        )
        raise

    _safe_unlink(txn_path)
    _safe_unlink(bak_path)
    print(
        f"STATUS.md：已归档 {len(arch_indices)} 段{byte_note} → {rel_arch}，保留 {len(kept_indices)} 段{extra_note}；"
        f"体积 {before_bytes}B → {after_bytes}B{over_tail}。"
    )
    return status_eol


def archive_status_file(
    root: Path,
    cfg: hl.HandoffConfig,
    keep: Optional[int] = None,
    today: Optional[date] = None,
    dry_run: bool = False,
    *,
    max_bytes: Optional[int] = None,
    min_keep: Optional[int] = None,
) -> Optional[str]:
    today = today or date.today()
    if dry_run:
        return _archive_status_file_impl(
            root, cfg, keep, today, True, max_bytes=max_bytes, min_keep=min_keep
        )
    with hl.status_lock(root, cfg):
        return _archive_status_file_impl(
            root, cfg, keep, today, False, max_bytes=max_bytes, min_keep=min_keep
        )


def archive_agents_sec3(
    root: Path,
    cfg: hl.HandoffConfig,
    agents_keep: int,
    today: date,
    dry_run: bool,
    status_eol: Optional[str] = None,
) -> None:
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        return

    raw_bytes = agents_path.read_bytes()
    agents_eol = hl.detect_eol(raw_bytes)
    raw = raw_bytes.decode("utf-8-sig")
    before_bytes = len(raw_bytes)

    s3 = hl.extract_sec3_info(raw, today)
    if not s3.exists:
        return

    lines = raw.splitlines()
    entries = s3.entries
    archivable = [(idx, blk) for idx, (kind, blk) in enumerate(entries) if kind == "archivable"]
    trailer_bullets = sum(
        1
        for kind, blk in entries
        if kind == "trailer" and blk and re.match(r"^[-*+]\s+(?!`?→)", blk[0])
    )
    snap_budget = max(1, agents_keep - trailer_bullets)
    if len(archivable) <= snap_budget:
        if before_bytes > 25_000:
            print(
                f"AGENTS.md：{before_bytes}B（>25KB），但 §3 总条数 {len(archivable) + trailer_bullets}（≤ {agents_keep}），"
                "体积主要在 §3.5 决策登记表等其他节（可按 §3.5 说明迁出全文）。"
            )
        return

    first_d = hl.latest_date("\n".join(archivable[0][1]), today)
    last_d = hl.latest_date("\n".join(archivable[-1][1]), today)
    reverse_chrono = bool(first_d and last_d and first_d > last_d)

    scored = []
    for pos, (entry_idx, blk) in enumerate(archivable):
        d = hl.latest_date("\n".join(blk), today)
        tie = -pos if reverse_chrono else pos
        scored.append(((d or date.min, tie), entry_idx))
    scored.sort(key=lambda x: x[0], reverse=True)
    keep_indices = {entry_idx for _, entry_idx in scored[:snap_budget]}

    to_archive_blocks = [
        "\n".join(blk).rstrip()
        for idx, (kind, blk) in enumerate(entries)
        if kind == "archivable" and idx not in keep_indices
    ]
    kept_entry_lines: list[str] = []
    for idx, (kind, blk) in enumerate(entries):
        if kind == "trailer" or idx in keep_indices:
            while blk and not blk[-1].strip():
                blk = blk[:-1]
            kept_entry_lines.extend(blk)

    arch_dates = [d for b in to_archive_blocks for d in [hl.latest_date(b, today)] if d is not None]
    arch_date_str = max(arch_dates).isoformat() if arch_dates else "历史"
    rel_arch = f"{cfg.docs_dir}/AGENTS_归档_至{arch_date_str}.md"
    arch_path = root / cfg.docs_dir / f"AGENTS_归档_至{arch_date_str}.md"

    clean_lead = [ln for ln in s3.lead_lines if ln.strip()]
    updated_lead = upsert_quote_ref(
        clean_lead,
        marker="AGENTS_归档_",
        default_prefix="更早的 §3 快照已归档到",
        ref_rel=rel_arch,
    )
    updated_lead = [ln for ln in updated_lead if ln.strip()]

    new_sec3_lines = [s3.heading_line] + updated_lead + kept_entry_lines + [""]
    new_lines = lines[: s3.start_line] + new_sec3_lines + lines[s3.end_line :]
    new_agents_lf = "\n".join(new_lines).rstrip() + "\n"
    new_agents_final = new_agents_lf.replace("\n", "\r\n") if agents_eol == "\r\n" else new_agents_lf
    after_bytes = len(new_agents_final.encode("utf-8"))

    if dry_run:
        print(
            f"[DRY-RUN] AGENTS.md §3：将归档 {len(to_archive_blocks)} 条 → {rel_arch}，"
            f"保留 {len(keep_indices)} 条快照（含阻塞共 {len(keep_indices) + trailer_bullets} 条）；体积 {before_bytes}B → {after_bytes}B。"
        )
        return

    arch_default_eol = status_eol if status_eol is not None else agents_eol
    append_or_create_archive(
        arch_path,
        header_title=f"AGENTS §3 归档（原样迁出，至 {arch_date_str}）",
        header_note="自 `AGENTS.md` §3 原样移出的旧快照条目，只作历史查阅；当前状态以 `AGENTS.md` §3 与 `STATUS.md` 为准。",
        body="\n\n".join(to_archive_blocks),
        default_eol=arch_default_eol,
    )
    hl.write_with_eol(agents_path, new_agents_lf, agents_eol)
    print(
        f"AGENTS.md §3：已归档 {len(to_archive_blocks)} 条 → {rel_arch}，"
        f"保留 {len(keep_indices)} 条快照（含阻塞共 {len(keep_indices) + trailer_bullets} 条）；体积 {before_bytes}B → {after_bytes}B。"
    )


def archive_decisions_sec35(
    root: Path,
    cfg: hl.HandoffConfig,
    today: date,
    dry_run: bool,
    status_eol: Optional[str] = None,
) -> None:
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        return

    raw_bytes = agents_path.read_bytes()
    agents_eol = hl.detect_eol(raw_bytes)
    raw = raw_bytes.decode("utf-8-sig")
    before_bytes = len(raw_bytes)

    doc = hl.parse_markdown(raw)
    sec_start: Optional[int] = None
    sec_end: int = len(doc.lines)
    for idx, b in enumerate(doc.blocks):
        if b.kind == "heading" and b.level in (2, 3):
            if re.match(r"^3\.5(?:\.(?!\d)|\s|$)", b.title) or "决策登记表" in b.title:
                sec_start = b.start_line
                sec_lvl = b.level
                for bj in doc.blocks[idx + 1 :]:
                    if bj.kind == "heading" and bj.level <= sec_lvl:
                        sec_end = bj.start_line
                        break
                break

    if sec_start is None:
        print("AGENTS.md §3.5：未找到 §3.5 决策登记表节，跳过。")
        return

    sec_tbl_blocks = [
        b for b in doc.blocks if sec_start <= b.start_line and b.end_line <= sec_end and b.kind == "table_row"
    ]
    hdr_blk: Optional[hl.Block] = None
    sep_blk: Optional[hl.Block] = None
    id_col = 0
    st_col: Optional[int] = None
    data_blocks: list[hl.Block] = []

    for pos, b in enumerate(sec_tbl_blocks):
        if b.is_separator:
            continue
        next_is_sep = (
            pos + 1 < len(sec_tbl_blocks)
            and sec_tbl_blocks[pos + 1].is_separator
            and sec_tbl_blocks[pos + 1].start_line <= b.start_line + 2
        )
        clean_cells = [c.strip(" *`") for c in b.cells]
        if hdr_blk is None and next_is_sep and any(c.upper() in ("ID", "编号", "决策ID") for c in clean_cells):
            hdr_blk = b
            sep_blk = sec_tbl_blocks[pos + 1]
            for ci, cname in enumerate(clean_cells):
                if cname.upper() in ("ID", "编号", "决策ID"):
                    id_col = ci
                elif cname in ("状态", "Status", "STATUS"):
                    st_col = ci
            prev_end = sep_blk.end_line
            for rb in sec_tbl_blocks[pos + 2 :]:
                if rb.is_separator or rb.start_line > prev_end:
                    break
                data_blocks.append(rb)
                prev_end = rb.end_line
            break

    if hdr_blk is None or sep_blk is None or st_col is None:
        print("AGENTS.md §3.5：未找到含“状态”列的决策登记表，跳过。")
        return

    superseded_blocks: list[hl.Block] = []
    kept_count = 0
    for rb in data_blocks:
        clean_cells = [c.strip(" *`") for c in rb.cells]
        raw_id = clean_cells[id_col] if id_col < len(clean_cells) else ""
        if not raw_id or raw_id.startswith("【") or hl.PLACEHOLDER_RE.search(raw_id):
            kept_count += 1
            continue
        raw_st = (clean_cells[st_col] if st_col < len(clean_cells) else "").upper()
        if raw_st == "SUPERSEDED":
            superseded_blocks.append(rb)
        else:
            kept_count += 1

    if not superseded_blocks:
        prefix = "[DRY-RUN] " if dry_run else ""
        print(f"{prefix}AGENTS.md §3.5：无 SUPERSEDED 决策行（保留 {kept_count} 行），无需归档。")
        return

    sup_text = "\n".join(rb.lines[0] for rb in superseded_blocks)
    d_sup = hl.latest_date(sup_text, today)
    arch_date_str = d_sup.isoformat() if d_sup is not None else today.isoformat()
    rel_arch = f"{cfg.docs_dir}/决策记录/决策登记表_已取代归档_至{arch_date_str}.md"
    arch_path = root / cfg.docs_dir / "决策记录" / f"决策登记表_已取代归档_至{arch_date_str}.md"

    lines = list(doc.lines)
    lead_before_tbl = lines[sec_start + 1 : hdr_blk.start_line]
    updated_lead = upsert_quote_ref(
        lead_before_tbl,
        marker="决策登记表_已取代归档_",
        default_prefix="已取代（SUPERSEDED）决策已原样归档到",
        ref_rel=rel_arch,
    )
    if updated_lead and updated_lead[-1].strip():
        updated_lead.append("")

    drop_lines = {ln_idx for rb in superseded_blocks for ln_idx in range(rb.start_line, rb.end_line)}
    tbl_and_after = [lines[idx] for idx in range(hdr_blk.start_line, sec_end) if idx not in drop_lines]

    new_lines = lines[: sec_start + 1] + updated_lead + tbl_and_after + lines[sec_end:]
    new_agents_lf = "\n".join(new_lines).rstrip() + "\n"
    new_agents_final = new_agents_lf.replace("\n", "\r\n") if agents_eol == "\r\n" else new_agents_lf
    after_bytes = len(new_agents_final.encode("utf-8"))

    if dry_run:
        print(
            f"[DRY-RUN] AGENTS.md §3.5：将归档 {len(superseded_blocks)} 条 SUPERSEDED 决策 → {rel_arch}，"
            f"保留 {kept_count} 行；体积 {before_bytes}B → {after_bytes}B。"
        )
        return

    arch_default_eol = status_eol if status_eol is not None else agents_eol
    table_chunk = "\n".join([hdr_blk.lines[0], sep_blk.lines[0], *(rb.lines[0] for rb in superseded_blocks)])
    append_or_create_archive(
        arch_path,
        header_title=f"决策登记表已取代条目归档（原样迁出，至 {arch_date_str}）",
        header_note="自 `AGENTS.md` §3.5 原样移出的 `SUPERSEDED` 旧决策行，只作历史查阅；现行有效决策以 `AGENTS.md` §3.5 为准。",
        body=table_chunk,
        default_eol=arch_default_eol,
    )
    hl.write_with_eol(agents_path, new_agents_lf, agents_eol)
    print(
        f"AGENTS.md §3.5：已归档 {len(superseded_blocks)} 条 SUPERSEDED 决策 → {rel_arch}，"
        f"保留 {kept_count} 行；体积 {before_bytes}B → {after_bytes}B。"
    )


def _escape_md_cell(val: str) -> str:
    s = re.sub(r"\s+", " ", val).strip()
    while s.endswith("\\") and not s.endswith("\\\\"):
        s = s[:-1].rstrip()
    parts: list[str] = []
    for sp in hl.parse_inlines(s):
        if sp.kind == "code":
            parts.append(sp.raw)
        else:
            parts.append(re.sub(r"(?<!\\)\|", r"\\|", sp.raw))
    return "".join(parts)


def _render_archived_cards_index(
    archived_files: list[Path],
    cfg: hl.HandoffConfig,
    today: date,
) -> str:
    entries: list[tuple[tuple[object, ...], str, str, str, str, str]] = []
    for afp in archived_files:
        text = hl.read_utf8(afp)
        hdr = hl.parse_card_header(text, afp.stem)
        cid = (hdr.card_id or hl.extract_card_id(afp.stem)).strip()
        fallback_name = afp.stem.split("_", 1)[1].strip() if "_" in afp.stem else afp.stem
        tname = re.sub(r"\s+", " ", hdr.task_name or fallback_name).strip()
        sym, st_label = hl.parse_card_state_label(text)
        state_str = st_label if sym is not None else "❓未知状态"
        dep = hdr.depends or "—"
        sort_k = hl.natural_card_sort_key(cid, afp.name)
        entries.append((sort_k, cid, tname, state_str, dep, afp.name))
    entries.sort(key=lambda x: x[0])

    lines = [
        "# 任务卡归档索引",
        "",
        f"> 共归档 {len(entries)} 张已收口/作废任务卡｜更新日期：{today.isoformat()}｜活跃任务卡清单见 `{cfg.index_file}`。",
        "",
        "| 编号 | 任务名 | 状态 | 依赖 | 文件 |",
        "|---|---|---|---|---|",
    ]
    for _, cid, tname, state_str, dep, fname in entries:
        lines.append(
            f"| {_escape_md_cell(cid)} | {_escape_md_cell(tname)} | "
            f"{_escape_md_cell(state_str)} | {_escape_md_cell(dep)} | `{fname}` |"
        )
    return "\n".join(lines) + "\n"


def _archived_index_rows_match(index_path: Path, expected_text: str) -> bool:
    if not index_path.is_file():
        return False
    cur_doc = hl.parse_markdown(hl.read_utf8(index_path))
    exp_doc = hl.parse_markdown(expected_text)
    cur_rows = [b.lines[0].strip() for b in cur_doc.blocks if b.kind == "table_row"]
    exp_rows = [b.lines[0].strip() for b in exp_doc.blocks if b.kind == "table_row"]
    return cur_rows == exp_rows


def archive_closed_cards(
    root: Path,
    cfg: hl.HandoffConfig,
    keep_closed: int,
    today: date,
    dry_run: bool,
    status_eol: Optional[str] = None,
) -> None:
    cards_dir = root / cfg.cards_dir
    if not cards_dir.is_dir():
        prefix = "[DRY-RUN] " if dry_run else ""
        print(f"{prefix}任务卡归档：未找到 {cfg.cards_dir}/，跳过。")
        return

    arch_dir = root / cfg.archived_cards_dir
    cards_res = cards_dir.resolve()
    arch_res = arch_dir.resolve()
    if arch_res == cards_res or arch_res in cards_res.parents:
        print(
            f"错误：archived_cards_dir（{cfg.archived_cards_dir!r}）与 cards_dir（{cfg.cards_dir!r}）相同或为其上级目录，拒绝执行任务卡归档。",
            file=sys.stderr,
        )
        return

    arch_index_path = arch_dir / hl.ARCHIVED_INDEX_FILENAME
    arch_index_rel = f"{cfg.archived_cards_dir}/{hl.ARCHIVED_INDEX_FILENAME}"

    eligible: list[tuple[date, tuple[object, ...], Path]] = []
    for fp in sorted(cards_dir.glob("*.md")):
        if not fp.is_file() or "复核" in fp.stem or fp.name == hl.ARCHIVED_INDEX_FILENAME:
            continue
        text = hl.read_utf8(fp)
        # SAFETY INVARIANT: ONLY closed cards (✅ / 🗄️) may ever be archived
        st_mark = hl.parse_card_state(text)
        if st_mark not in hl.CLOSED:
            continue
        hdr = hl.parse_card_header(text, fp.stem)
        cid = (hdr.card_id or hl.extract_card_id(fp.stem)).strip()
        doc = hl.parse_markdown(text, strip_comments=True)
        prog_blocks = hl.extract_progress_blocks(doc)
        prog_text = "\n".join(b.visible_text(include_code=True) for b in prog_blocks)
        card_date = hl.latest_date(prog_text, today) if prog_text else None
        if card_date is None:
            card_date = hl.latest_date(text, today)
        eligible.append((card_date or date.min, hl.natural_card_sort_key(cid, fp.name), fp))

    eligible.sort(key=lambda item: (item[0], item[1]))
    total_closed = len(eligible)
    if keep_closed == 0:
        to_move = eligible
        kept_closed: list[tuple[date, tuple[object, ...], Path]] = []
    elif total_closed <= keep_closed:
        to_move = []
        kept_closed = eligible
    else:
        to_move = eligible[:-keep_closed]
        kept_closed = eligible[-keep_closed:]

    movable: list[Path] = []
    skipped_collisions: list[str] = []
    for _, _, fp in to_move:
        dst = arch_dir / fp.name
        if dst.exists():
            skipped_collisions.append(fp.name)
            print(
                f"警告：归档目标已存在，跳过以避免覆盖：{cfg.archived_cards_dir}/{fp.name}",
                file=sys.stderr,
            )
        else:
            movable.append(fp)

    existing_archived = hl.list_archived_cards(root, cfg)
    kept_cnt = len(kept_closed) + len(skipped_collisions)
    skip_note = f"（另有 {len(skipped_collisions)} 张同名冲突已跳过）" if skipped_collisions else ""

    if dry_run:
        if not movable and not existing_archived:
            print(
                f"[DRY-RUN] 任务卡归档：热区共 {total_closed} 张已收口/作废卡（≤ {keep_closed}），"
                f"保留 {kept_cnt} 张{skip_note}，无需归档。"
            )
            return
        print(
            f"[DRY-RUN] 任务卡归档：将移动 {len(movable)} 张已收口/作废卡 → {cfg.archived_cards_dir}/，"
            f"保留 {kept_cnt} 张{skip_note}；索引路径 {arch_index_rel}。"
        )
        return

    moved_cnt = 0
    if movable:
        arch_dir.mkdir(parents=True, exist_ok=True)
        for fp in movable:
            dst = arch_dir / fp.name
            if dst.exists():
                print(
                    f"警告：归档目标已存在，跳过以避免覆盖：{cfg.archived_cards_dir}/{fp.name}",
                    file=sys.stderr,
                )
                continue
            shutil.move(str(fp), str(dst))
            moved_cnt += 1

    all_archived = hl.list_archived_cards(root, cfg)
    if not all_archived:
        print(
            f"任务卡归档：热区共 {total_closed} 张已收口/作废卡（≤ {keep_closed}），"
            f"保留 {kept_cnt} 张{skip_note}，无需归档。"
        )
        return

    index_text = _render_archived_cards_index(all_archived, cfg, today)
    need_write_index = moved_cnt > 0 or not _archived_index_rows_match(arch_index_path, index_text)
    if need_write_index:
        index_eol = hl.detect_eol(arch_index_path.read_bytes()) if arch_index_path.is_file() else (status_eol or "\n")
        arch_dir.mkdir(parents=True, exist_ok=True)
        hl.write_with_eol(arch_index_path, index_text, index_eol)

    if moved_cnt > 0:
        print(
            f"任务卡归档：已移动 {moved_cnt} 张已收口/作废卡 → {cfg.archived_cards_dir}/，"
            f"保留 {kept_cnt} 张{skip_note}；已重建索引 {arch_index_rel}（共 {len(all_archived)} 张）。"
        )
    elif need_write_index:
        print(
            f"任务卡归档：无新卡移动（保留 {kept_cnt} 张{skip_note}）；"
            f"已同步归档索引 {arch_index_rel}（共 {len(all_archived)} 张）。"
        )
    else:
        print(
            f"任务卡归档：热区共 {total_closed} 张已收口/作废卡（≤ {keep_closed}），"
            f"保留 {kept_cnt} 张{skip_note}，归档索引 {arch_index_rel}（共 {len(all_archived)} 张）已是最新。"
        )


@dataclass(frozen=True)
class _ParsedDecisionEntry:
    disp_id: str
    status: str
    decision: str
    value: str
    date_str: str
    raw_line: str


@dataclass(frozen=True)
class _ParsedDecisionTableSpan:
    hdr_line: str
    sep_line: str
    start_line: int
    end_line: int
    entries: tuple[_ParsedDecisionEntry, ...]


def _extract_decision_table_span(
    tbl_blocks: list[hl.Block],
    today: date,
) -> Optional[_ParsedDecisionTableSpan]:
    hdr_blk: Optional[hl.Block] = None
    sep_blk: Optional[hl.Block] = None
    hdr_cells: list[str] = []
    contiguous_rows: list[hl.Block] = []

    for pos, b in enumerate(tbl_blocks):
        if b.is_separator:
            continue
        next_is_sep = (
            pos + 1 < len(tbl_blocks)
            and tbl_blocks[pos + 1].is_separator
            and tbl_blocks[pos + 1].start_line <= b.start_line + 2
        )
        clean_cells = [c.strip(" *`") for c in b.cells]
        if next_is_sep and any(c.upper() in ("ID", "编号", "决策ID") for c in clean_cells):
            hdr_blk = b
            sep_blk = tbl_blocks[pos + 1]
            hdr_cells = clean_cells
            prev_end = sep_blk.end_line
            for rb in tbl_blocks[pos + 2 :]:
                if rb.is_separator or rb.start_line > prev_end:
                    break
                contiguous_rows.append(rb)
                prev_end = rb.end_line
            break

    if hdr_blk is None or sep_blk is None:
        return None

    id_col = 0
    st_col: Optional[int] = None
    dec_col: Optional[int] = None
    val_col: Optional[int] = None
    date_col: Optional[int] = None
    for ci, cname in enumerate(hdr_cells):
        cu = cname.upper()
        if cu in ("ID", "编号", "决策ID"):
            id_col = ci
        elif st_col is None and cname in ("状态", "Status", "STATUS"):
            st_col = ci
        elif dec_col is None and ("决策" in cname or cname in ("事项", "决定", "名称", "Decision", "DECISION")):
            dec_col = ci
        elif val_col is None and any(k in cname for k in ("取值", "口径", "内容", "结论", "Value", "VALUE")):
            val_col = ci
        elif date_col is None and (cname in ("日期", "时间", "Date", "DATE") or "日期" in cname):
            date_col = ci

    if dec_col is None:
        used = {id_col, *(c for c in (st_col, val_col, date_col) if c is not None)}
        dec_col = next((i for i in range(len(hdr_cells)) if i not in used), None)

    entries: list[_ParsedDecisionEntry] = []
    for rb in contiguous_rows:
        cells = list(rb.cells)
        raw_id = cells[id_col].strip(" *`") if id_col < len(cells) else ""
        if not raw_id or raw_id.startswith("【") or hl.PLACEHOLDER_RE.search(raw_id):
            continue
        raw_st = (cells[st_col].strip(" *`").upper() if st_col is not None and st_col < len(cells) else "ACTIVE")
        status = raw_st or "ACTIVE"
        dec_txt = cells[dec_col].strip() if dec_col is not None and dec_col < len(cells) else "—"
        val_txt = cells[val_col].strip() if val_col is not None and val_col < len(cells) else "—"
        if date_col is not None and date_col < len(cells):
            dt_txt = cells[date_col].strip() or "—"
        else:
            d_row = hl.latest_date(rb.lines[0], today)
            dt_txt = d_row.isoformat() if d_row is not None else "—"
        entries.append(
            _ParsedDecisionEntry(
                disp_id=raw_id,
                status=status,
                decision=dec_txt or "—",
                value=val_txt or "—",
                date_str=dt_txt,
                raw_line=rb.lines[0],
            )
        )

    if not entries:
        return None
    end_line = contiguous_rows[-1].end_line if contiguous_rows else sep_blk.end_line
    return _ParsedDecisionTableSpan(
        hdr_line=hdr_blk.lines[0],
        sep_line=sep_blk.lines[0],
        start_line=hdr_blk.start_line,
        end_line=end_line,
        entries=tuple(entries),
    )


def split_decisions_registry(
    root: Path,
    cfg: hl.HandoffConfig,
    decisions_per_volume: int,
    today: date,
    dry_run: bool,
    status_eol: Optional[str] = None,
) -> None:
    dec_dir = root / cfg.docs_dir / "决策记录"
    dec_dir_rel = f"{cfg.docs_dir}/决策记录"
    full_path = dec_dir / "决策登记表_全文.md"
    full_rel = f"{dec_dir_rel}/决策登记表_全文.md"
    active_index_path = dec_dir / "决策登记表_活跃索引.md"
    active_index_rel = f"{dec_dir_rel}/决策登记表_活跃索引.md"
    agents_path = root / "AGENTS.md"

    source_kind: Optional[str] = None
    span: Optional[_ParsedDecisionTableSpan] = None
    agents_raw_bytes = b""
    agents_eol = "\n"
    agents_doc: Optional[hl.ParsedDoc] = None
    source_eol = status_eol or "\n"

    # 1) Prefer <docs_dir>/决策记录/决策登记表_全文.md when present with >=1 data row
    if full_path.is_file():
        full_bytes = full_path.read_bytes()
        full_doc = hl.parse_markdown(full_bytes.decode("utf-8-sig"))
        full_tbls = [b for b in full_doc.blocks if b.kind == "table_row"]
        cand = _extract_decision_table_span(full_tbls, today)
        if cand is not None:
            source_kind = "full_file"
            span = cand
            source_eol = hl.detect_eol(full_bytes)

    # 2) Else inspect AGENTS.md §3.5 decision table
    if span is None and agents_path.is_file():
        agents_raw_bytes = agents_path.read_bytes()
        agents_eol = hl.detect_eol(agents_raw_bytes)
        agents_doc = hl.parse_markdown(agents_raw_bytes.decode("utf-8-sig"))
        sec_start: Optional[int] = None
        sec_end: int = len(agents_doc.lines)
        for idx, b in enumerate(agents_doc.blocks):
            if b.kind == "heading" and b.level in (2, 3):
                if re.match(r"^3\.5(?:\.(?!\d)|\s|$)", b.title) or "决策登记表" in b.title:
                    sec_start = b.start_line
                    sec_lvl = b.level
                    for bj in agents_doc.blocks[idx + 1 :]:
                        if bj.kind == "heading" and bj.level <= sec_lvl:
                            sec_end = bj.start_line
                            break
                    break
        if sec_start is not None:
            sec_tbls = [
                b
                for b in agents_doc.blocks
                if b.kind == "table_row" and sec_start <= b.start_line and b.end_line <= sec_end
            ]
            cand = _extract_decision_table_span(sec_tbls, today)
            if cand is not None:
                source_kind = "agents"
                span = cand
                source_eol = status_eol if status_eol is not None else agents_eol

    # 3) Else nothing to split (idempotent)
    if span is None or source_kind is None:
        prefix = "[DRY-RUN] " if dry_run else ""
        print(f"{prefix}决策登记表分卷：无待分卷的决策行，跳过。")
        return

    entries = list(span.entries)
    total_rows = len(entries)
    active_cnt = sum(1 for e in entries if e.status != "SUPERSEDED")
    sup_cnt = sum(1 for e in entries if e.status == "SUPERSEDED")
    num_vols = (total_rows + decisions_per_volume - 1) // decisions_per_volume
    pad = 3 if num_vols >= 100 else 2

    vol_files: list[tuple[Path, str, str, str, int, int, str]] = []
    active_rows: list[tuple[_ParsedDecisionEntry, str]] = []

    for v_idx in range(1, num_vols + 1):
        chunk = entries[(v_idx - 1) * decisions_per_volume : v_idx * decisions_per_volume]
        vol_num_str = f"{v_idx:0{pad}d}"
        vol_name = f"决策登记表_第{vol_num_str}卷.md"
        vol_path = dec_dir / vol_name
        first_id = chunk[0].disp_id
        last_id = chunk[-1].disp_id
        id_range = f"{first_id} ～ {last_id}"
        v_active = sum(1 for e in chunk if e.status != "SUPERSEDED")
        v_sup = sum(1 for e in chunk if e.status == "SUPERSEDED")
        vol_body = "\n".join(
            [
                f"# 决策登记表 — 第 {vol_num_str} 卷（{id_range}）",
                "",
                f"> 共 {len(chunk)} 条决策（ACTIVE {v_active} 条 / SUPERSEDED {v_sup} 条）｜更新日期：{today.isoformat()}｜活跃索引见 `决策登记表_活跃索引.md`。",
                "",
                span.hdr_line,
                span.sep_line,
                *(e.raw_line for e in chunk),
            ]
        ) + "\n"
        vol_files.append((vol_path, vol_name, vol_num_str, id_range, v_active, len(chunk), vol_body))
        for e in chunk:
            if e.status != "SUPERSEDED":
                active_rows.append((e, vol_name))

    idx_lines = [
        "# 决策登记表 — 活跃索引",
        "",
        f"> 共 {total_rows} 条决策（ACTIVE {active_cnt} 条 / SUPERSEDED {sup_cnt} 条），分 {num_vols} 卷存档｜更新日期：{today.isoformat()}。",
        "",
        "## 分卷目录",
        "",
        "| 卷号 | 决策范围 | ACTIVE / 总条数 | 文件 |",
        "|---|---|---|---|",
    ]
    for _, vol_name, vol_num_str, id_range, v_active, v_total, _ in vol_files:
        idx_lines.append(f"| 第 {vol_num_str} 卷 | {_escape_md_cell(id_range)} | {v_active} / {v_total} | `{vol_name}` |")

    idx_lines.extend(
        [
            "",
            "## 当前有效决策（ACTIVE）",
            "",
            "| ID | 决策 | 取值/口径 | 日期 | 所在卷 |",
            "|---|---|---|---|---|",
        ]
    )
    for e, vol_name in active_rows:
        idx_lines.append(
            f"| {_escape_md_cell(e.disp_id)} | {_escape_md_cell(e.decision)} | "
            f"{_escape_md_cell(e.value)} | {_escape_md_cell(e.date_str)} | `{vol_name}` |"
        )
    active_index_text = "\n".join(idx_lines) + "\n"

    new_agents_lf = ""
    before_bytes = len(agents_raw_bytes)
    after_bytes = before_bytes
    if source_kind == "agents" and agents_doc is not None:
        ag_lines = list(agents_doc.lines)
        summary_block = [
            f"> 决策登记表已按卷迁出（共 {total_rows} 条：ACTIVE {active_cnt} 条 / SUPERSEDED {sup_cnt} 条，分 {num_vols} 卷），完整活跃索引见 `{active_index_rel}`。",
            "",
            "| 卷号 | 决策范围 | 有效/总条数 | 文件 |",
            "|---|---|---|---|",
            *(
                f"| 第 {vol_num_str} 卷 | {_escape_md_cell(id_range)} | {v_active} / {v_total} | `{dec_dir_rel}/{vol_name}` |"
                for _, vol_name, vol_num_str, id_range, v_active, v_total, _ in vol_files
            ),
        ]
        new_ag_lines = ag_lines[: span.start_line] + summary_block + ag_lines[span.end_line :]
        new_agents_lf = "\n".join(new_ag_lines).rstrip() + "\n"
        new_agents_final = new_agents_lf.replace("\n", "\r\n") if agents_eol == "\r\n" else new_agents_lf
        after_bytes = len(new_agents_final.encode("utf-8"))

    vol_list_str = f"{dec_dir_rel}/决策登记表_第{1:0{pad}d}卷.md" + (
        f" … 第{num_vols:0{pad}d}卷.md" if num_vols > 1 else ""
    )
    if dry_run:
        if source_kind == "agents":
            print(
                f"[DRY-RUN] 决策登记表分卷（来源：AGENTS.md §3.5）：将拆分 {total_rows} 条决策"
                f"（ACTIVE {active_cnt} / SUPERSEDED {sup_cnt}）→ {num_vols} 卷（{vol_list_str}）"
                f"与活跃索引 {active_index_rel}；AGENTS.md 体积 {before_bytes}B → {after_bytes}B。"
            )
        else:
            print(
                f"[DRY-RUN] 决策登记表分卷（来源：{full_rel}）：将拆分 {total_rows} 条决策"
                f"（ACTIVE {active_cnt} / SUPERSEDED {sup_cnt}）→ {num_vols} 卷（{vol_list_str}）"
                f"与活跃索引 {active_index_rel}（保留原全文文件，不改 AGENTS.md）。"
            )
        return

    dec_dir.mkdir(parents=True, exist_ok=True)
    for vol_path, _, _, _, _, _, vol_body in vol_files:
        hl.write_with_eol(vol_path, vol_body, source_eol)
    hl.write_with_eol(active_index_path, active_index_text, source_eol)

    if source_kind == "agents":
        hl.write_with_eol(agents_path, new_agents_lf, agents_eol)
        print(
            f"决策登记表分卷（来源：AGENTS.md §3.5）：已拆分 {total_rows} 条决策"
            f"（ACTIVE {active_cnt} / SUPERSEDED {sup_cnt}）→ {num_vols} 卷（{vol_list_str}）"
            f"与活跃索引 {active_index_rel}；AGENTS.md 体积 {before_bytes}B → {after_bytes}B。"
        )
    else:
        print(
            f"决策登记表分卷（来源：{full_rel}）：已拆分 {total_rows} 条决策"
            f"（ACTIVE {active_cnt} / SUPERSEDED {sup_cnt}）→ {num_vols} 卷（{vol_list_str}）"
            f"与活跃索引 {active_index_rel}（原全文文件已保留）。"
        )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="归档 STATUS.md 旧交接段、AGENTS.md §3 旧快照、§3.5 决策表与旧已收口任务卡")
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument(
        "--keep",
        "-k",
        type=int,
        default=None,
        help="STATUS.md 保留最近 N 段交接（优先级：CLI > handoff_config.json status_keep_blocks > 默认 5）",
    )
    parser.add_argument(
        "--max-bytes",
        type=int,
        default=None,
        help="STATUS.md UTF-8 字节上限，传 0 关闭字节阈值（优先级：CLI > handoff_config.json status_max_bytes > 默认 15000）",
    )
    parser.add_argument(
        "--min-keep",
        type=int,
        default=None,
        help="字节触发归档时归档后保留总段数（含钉住段）下限，运行时自动夹紧 ≤ --keep（优先级：CLI > handoff_config.json status_min_keep_blocks > 默认 2）",
    )
    parser.add_argument("--agents-keep", type=int, default=5, help="AGENTS.md §3 保留最近 M 条快照（默认 5）")
    parser.add_argument(
        "--archive-decisions",
        action="store_true",
        help="将 AGENTS.md §3.5 决策登记表中状态为 SUPERSEDED 的旧行原样迁至 文档/决策记录/",
    )
    parser.add_argument(
        "--archive-cards",
        action="store_true",
        help="将超过 --keep-closed 的旧已收口/作废任务卡迁至 archived_cards_dir 并重建归档索引",
    )
    parser.add_argument(
        "--keep-closed",
        type=int,
        default=15,
        help="配合 --archive-cards 使用：热区保留最近 N 张已收口/作废卡，0 表示全部归档（默认 15）",
    )
    parser.add_argument(
        "--split-decisions",
        action="store_true",
        help="将决策登记表按卷拆分为 <docs_dir>/决策记录/决策登记表_第XX卷.md 与活跃索引",
    )
    parser.add_argument(
        "--decisions-per-volume",
        type=int,
        default=50,
        help="配合 --split-decisions 使用：每卷包含最多 N 条决策（默认 50）",
    )
    parser.add_argument("--today", help="YYYY-MM-DD，覆盖今天日期（测试用）")
    parser.add_argument("--dry-run", action="store_true", help="只预览不写文件")
    parser.add_argument("--version", "-V", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    if (args.keep is not None and args.keep < 1) or args.agents_keep < 1:
        print("错误：--keep 与 --agents-keep 必须 >= 1", file=sys.stderr)
        return 2
    if args.max_bytes is not None and args.max_bytes < 0:
        print("错误：--max-bytes 必须 >= 0（0 表示关闭字节阈值）", file=sys.stderr)
        return 2
    if args.min_keep is not None and args.min_keep < 1:
        print("错误：--min-keep 必须 >= 1", file=sys.stderr)
        return 2
    if args.keep_closed < 0:
        print("错误：--keep-closed 必须 >= 0", file=sys.stderr)
        return 2
    if args.decisions_per_volume < 1:
        print("错误：--decisions-per-volume 必须 >= 1", file=sys.stderr)
        return 2

    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"错误：项目根不是目录：{root}", file=sys.stderr)
        return 2
    has_entry = (root / "STATUS.md").is_file() or (root / "AGENTS.md").is_file()
    if not has_entry and not (args.archive_cards or args.split_decisions):
        print(f"错误：未找到 STATUS.md 或 AGENTS.md：{root}", file=sys.stderr)
        return 2

    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    cfg = hl.load_handoff_config(root)
    for w in cfg.warnings:
        print(f"提示：{w}")
    try:
        status_eol = archive_status_file(
            root,
            cfg,
            args.keep,
            today,
            args.dry_run,
            max_bytes=args.max_bytes,
            min_keep=args.min_keep,
        )
        archive_agents_sec3(root, cfg, args.agents_keep, today, args.dry_run, status_eol=status_eol)
        if args.archive_decisions:
            archive_decisions_sec35(root, cfg, today, args.dry_run, status_eol=status_eol)
        if args.split_decisions:
            split_decisions_registry(
                root, cfg, args.decisions_per_volume, today, args.dry_run, status_eol=status_eol
            )
        if args.archive_cards:
            archive_closed_cards(root, cfg, args.keep_closed, today, args.dry_run, status_eol=status_eol)
    except (RuntimeError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
