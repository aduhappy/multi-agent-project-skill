#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""archive_status.py — 一键归档 STATUS.md 旧交接段、AGENTS.md §3 旧快照、§3.5 决策表与旧已收口任务卡（multi-agent-project 配套）

用法：
    python scripts/archive_status.py                      # 保留 STATUS 最近 10 段、AGENTS §3 最近 5 条
    python scripts/archive_status.py PATH --keep 10       # 指定项目根与保留段数
    python scripts/archive_status.py PATH --archive-decisions  # 一并归档 AGENTS §3.5 中 SUPERSEDED 旧行
    python scripts/archive_status.py PATH --archive-cards [--keep-closed 15]  # 归档旧已收口/作废任务卡并重建归档索引
    python scripts/archive_status.py PATH --split-decisions [--decisions-per-volume 50]  # 按卷拆分决策登记表并生成活跃索引
    python scripts/archive_status.py PATH --dry-run       # 只预览不写盘
    python scripts/archive_status.py --version            # 查看脚本版本号

行为：
  - STATUS.md：交接段数 > --keep（默认 10）时，保留最近 N 段，其余原样移到
    文档/STATUS_归档_至<日期>.md（同日归档文件已存在则追加），并在入口头部留一行 `>` 引用。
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
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Optional

sys.dont_write_bytecode = True

__version__ = "0.6.0"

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


def append_or_create_archive(
    arch_path: Path, header_title: str, header_note: str, body: str, default_eol: str
) -> None:
    arch_path.parent.mkdir(parents=True, exist_ok=True)
    chunk = body.strip("\r\n").rstrip() + "\n"
    if arch_path.is_file() and arch_path.stat().st_size > 0:
        existing_raw, arch_eol = hl.read_utf8_and_eol(arch_path)
        existing = existing_raw.rstrip()
        hl.write_with_eol(arch_path, existing + "\n\n" + chunk, arch_eol)
    else:
        header = f"# {header_title}\n\n> {header_note}\n\n"
        hl.write_with_eol(arch_path, header + chunk, default_eol)


def archive_status_file(
    root: Path, cfg: hl.HandoffConfig, keep: int, today: date, dry_run: bool
) -> Optional[str]:
    status_path = root / "STATUS.md"
    if not status_path.is_file():
        print("STATUS.md：不存在，跳过。")
        return None

    raw_bytes = status_path.read_bytes()
    status_eol = hl.detect_eol(raw_bytes)
    raw = raw_bytes.decode("utf-8-sig")
    before_bytes = len(raw_bytes)
    sdoc = hl.parse_status_document(raw)
    preamble, blocks, gaps, postamble = sdoc.preamble, sdoc.blocks, sdoc.gaps, sdoc.postamble
    total = len(blocks)
    if total <= keep:
        print(f"STATUS.md：共 {total} 段交接（≤ {keep}），无需归档（{before_bytes}B）。")
        return status_eol

    d_first = hl.block_latest_date(blocks[0], today)
    d_last = hl.block_latest_date(blocks[-1], today)
    if d_first and d_last and d_first > d_last:
        quota_kept = set(range(keep))
        cand_arch = list(range(keep, total))
    else:
        cand_arch = list(range(total - keep))
        quota_kept = set(range(total - keep, total))

    active_cids = hl.collect_active_card_ids(root, cfg)
    pinned_arch = {
        idx for idx in cand_arch if hl.block_mentions_active_card(blocks[idx], active_cids)
    }
    extra_kept = len(pinned_arch)
    arch_indices = [idx for idx in cand_arch if idx not in pinned_arch]
    kept_indices = sorted(quota_kept | pinned_arch)

    if not arch_indices:
        prefix = "[DRY-RUN] " if dry_run else ""
        print(
            f"{prefix}STATUS.md：共 {total} 段交接，保留 {len(kept_indices)} 段（因此多留了 {extra_kept} 段），无需归档（{before_bytes}B）。"
        )
        return status_eol

    to_archive = [blocks[i] for i in arch_indices]
    arch_chunks: list[str] = []
    for ai in arch_indices:
        if gaps[ai]:
            arch_chunks.append(gaps[ai])
        arch_chunks.append(blocks[ai])

    kept_chunks: list[str] = []
    first_kept = kept_indices[0]
    if first_kept > 0 and not gaps[first_kept] and blocks[first_kept].startswith("### "):
        prev_containers = [g for g in gaps[:first_kept] if g.startswith("## ")]
        if prev_containers:
            kept_chunks.append(prev_containers[-1])
    for ki in kept_indices:
        if gaps[ki]:
            kept_chunks.append(gaps[ki])
        kept_chunks.append(blocks[ki])

    arch_dates = [
        d
        for b in to_archive
        for d in [hl.block_latest_date(b, today)]
        if d is not None
    ]
    arch_date_str = max(arch_dates).isoformat() if arch_dates else today.isoformat()
    rel_arch = f"{cfg.docs_dir}/STATUS_归档_至{arch_date_str}.md"
    arch_path = root / cfg.docs_dir / f"STATUS_归档_至{arch_date_str}.md"

    new_preamble = upsert_quote_ref(
        preamble,
        marker="STATUS_归档_",
        default_prefix="更早的交接段已归档到",
        ref_rel=rel_arch,
    )
    parts = ["\n".join(new_preamble).rstrip(), "\n\n".join(kept_chunks)]
    post_str = hl.trim_blank_lines(postamble) if postamble else ""
    if post_str:
        parts.append(post_str)
    new_status_lf = "\n\n".join(p for p in parts if p) + "\n"
    new_status_final = new_status_lf.replace("\n", "\r\n") if status_eol == "\r\n" else new_status_lf
    after_bytes = len(new_status_final.encode("utf-8"))

    extra_note = f"（因此多留了 {extra_kept} 段）" if extra_kept else ""
    if dry_run:
        print(
            f"[DRY-RUN] STATUS.md：将归档 {len(to_archive)} 段 → {rel_arch}，保留 {len(kept_indices)} 段{extra_note}；"
            f"体积 {before_bytes}B → {after_bytes}B。"
        )
        return status_eol

    append_or_create_archive(
        arch_path,
        header_title=f"STATUS 归档（原样迁出，至 {arch_date_str}）",
        header_note="自 `STATUS.md` 原样移出的旧交接段，只作历史查阅；当前状态以 `AGENTS.md` §3 与 `STATUS.md` 为准。",
        body="\n\n".join(arch_chunks),
        default_eol=status_eol,
    )
    hl.write_with_eol(status_path, new_status_lf, status_eol)
    warn_tail = "（注意：仍 >40KB，可调小 --keep）" if after_bytes > 40_000 else ""
    print(
        f"STATUS.md：已归档 {len(to_archive)} 段 → {rel_arch}，保留 {len(kept_indices)} 段{extra_note}；"
        f"体积 {before_bytes}B → {after_bytes}B{warn_tail}。"
    )
    return status_eol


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
    parser.add_argument("--keep", "-k", type=int, default=10, help="STATUS.md 保留最近 N 段交接（默认 10）")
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

    if args.keep < 1 or args.agents_keep < 1:
        print("错误：--keep 与 --agents-keep 必须 >= 1", file=sys.stderr)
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
    status_eol = archive_status_file(root, cfg, args.keep, today, args.dry_run)
    archive_agents_sec3(root, cfg, args.agents_keep, today, args.dry_run, status_eol=status_eol)
    if args.archive_decisions:
        archive_decisions_sec35(root, cfg, today, args.dry_run, status_eol=status_eol)
    if args.split_decisions:
        split_decisions_registry(
            root, cfg, args.decisions_per_volume, today, args.dry_run, status_eol=status_eol
        )
    if args.archive_cards:
        archive_closed_cards(root, cfg, args.keep_closed, today, args.dry_run, status_eol=status_eol)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
