#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pack_gemini_web.py — 从上游 multi-agent-project-skill Git 仓库一键导出干净的 Gemini Web 技能包（纯标准库）

功能：
  1. 完整保留 SKILL.md、通用 assets/*（7 个治理脚本 + 全部 Markdown 模板）与通用 references/*；
  2. 自动剔除仅本机使用的 `assets/mirasim/`、`references/mirasim.md`、`tests/`、`devtools/`、`.git*`、`__pycache__`
     （缩减约 50% 体积，并避免本机进程管理/HTML lexer 字面量触发云端技能库 `ZIP_NOT_CLEAN` 安全误拦）；
  3. 自动将上游隐藏或特殊后缀薄指针映射为云端技能库兼容文件名：
     - `assets/.cursorrules` -> `assets/cursorrules.md`
     - `assets/multi-agent.mdc` -> `assets/multi-agent.mdc.md`
  4. 打包前强制校验 `assets/协作规矩.md` 首行版本与 LF 正文 SHA-256（A016），并对包内文件做静态洁净扫描。

用法：
    python devtools/pack_gemini_web.py                         # 默认输出 dist/multi-agent-project-gemini-web.zip
    python devtools/pack_gemini_web.py -o /tmp/skill_web.zip   # 指定输出路径
    python devtools/pack_gemini_web.py --dir /tmp/skill_dir    # 同时导出解压态目录
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Optional

sys.dont_write_bytecode = True

EXCLUDED_REL_PREFIXES = (
    "assets/mirasim/",
    "references/mirasim.md",
    "tests/",
    "devtools/",
    "dist/",
    ".git/",
    ".github/",
)
EXCLUDED_FILENAMES = frozenset({
    ".gitignore",
    ".gitattributes",
    ".DS_Store",
    "Thumbs.db",
})
RENAME_MAP = {
    "assets/.cursorrules": "assets/cursorrules.md",
    "assets/multi-agent.mdc": "assets/multi-agent.mdc.md",
}
ALLOWED_TOP_ITEMS = frozenset({"SKILL.md", "assets", "references"})

CORE_SCRIPTS = (
    "handoff_lib.py",
    "check_handoff.py",
    "sync_board.py",
    "archive_status.py",
    "upgrade.py",
    "fingerprint.py",
    "cloud_drop.py",
)

# Explicit release allowlist prevents stray temp/editor files (e.g. assets/extra.tmp) from leaking into the web ZIP
RELEASE_ASSET_FILES = frozenset({
    *CORE_SCRIPTS,
    ".cursorrules",
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    "ROOT_AGENTS.md",
    "STATUS.md",
    "copilot-instructions.md",
    "multi-agent.mdc",
    "scripts_README.md",
    "任务卡_README.md",
    "任务卡_模板.md",
    "关键数字.md",
    "协作规矩.md",
    "对外名称对照.md",
    "来源.txt",
    "环境坑.md",
    "经验教训.md",
    "迁移协议.md",
})
RELEASE_REFERENCE_FILES = frozenset({
    "advanced.md",
    "example_filled_AGENTS.md",
    "gemini_drive_bridge.md",
    "install.md",
    "interview.md",
    "multi_line.md",
})

# Patterns that previously tripped Gemini Web's automated skill ZIP_NOT_CLEAN scanner in mirasim scripts
SCANNER_TRIPWIRE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("os.kill/killpg", re.compile(r"\bos\.kill(?:pg)?\s*\(")),
    ("--purge-native", re.compile(r"--purge-native")),
    ("raw <script tag literal", re.compile(r"<script[\s>]", re.I)),
)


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


def _assert_no_symlink_in_relpath(repo_root: Path, rel_path: str) -> None:
    cur = repo_root
    for part in rel_path.split("/"):
        cur = cur / part
        if _is_symlink_or_junction(cur):
            raise RuntimeError(f"安全拦截：禁止打包符号链接或目录联接 {rel_path}")


def _assert_no_symlink_in_path_chain(raw_path: Path, label: str) -> None:
    """Inspect every component from filesystem root to `raw_path` BEFORE calling `.resolve()` so relative/ancestor symlinks & junctions are caught."""
    expanded = raw_path.expanduser()
    abs_unres = expanded if expanded.is_absolute() else (Path.cwd() / expanded)
    parts = [p for p in abs_unres.parts if p != "."]
    if not parts:
        return
    cur = Path(parts[0])
    if _is_symlink_or_junction(cur):
        raise RuntimeError(f"安全拦截：{label} 路径含符号链接或目录联接：{cur}")
    for part in parts[1:]:
        cur = cur / part
        if _is_symlink_or_junction(cur):
            raise RuntimeError(f"安全拦截：{label} 路径含符号链接或目录联接：{cur}")


def _validate_safe_output_zip(raw_out_zip: Path, repo_root: Path) -> Path:
    expanded = raw_out_zip.expanduser()
    abs_unres = expanded if expanded.is_absolute() else (repo_root / expanded)
    _assert_no_symlink_in_path_chain(abs_unres, "-o/--output")
    z_res = abs_unres.resolve()
    r_res = repo_root.resolve()
    if z_res == r_res or z_res in r_res.parents:
        raise RuntimeError(f"安全拦截：-o/--output 不能指向仓库根或其上级目录：{z_res}")
    if r_res in z_res.parents:
        rel_in_repo = z_res.relative_to(r_res).parts
        if not rel_in_repo or rel_in_repo[0] != "dist":
            raise RuntimeError(f"安全拦截：-o/--output 若位于仓库内仅允许置于 dist/ 目录，禁止覆写仓库文件 {z_res}")
    if abs_unres.exists() and abs_unres.is_dir():
        raise RuntimeError(f"安全拦截：-o/--output 指向已有目录：{abs_unres}")
    return z_res


def _validate_safe_export_dir(raw_d_root: Path, repo_root: Path, out_zip: Path) -> Path:
    expanded = raw_d_root.expanduser()
    abs_unres = expanded if expanded.is_absolute() else (Path.cwd() / expanded)
    _assert_no_symlink_in_path_chain(abs_unres, "--dir")
    d_res = abs_unres.resolve()
    r_res = repo_root.resolve()
    z_res = out_zip.resolve()
    if d_res == r_res or d_res in r_res.parents:
        raise RuntimeError(f"安全拦截：--dir 不能指向技能仓库根或其上级目录：{d_res}")
    if z_res == d_res or d_res in z_res.parents or z_res in d_res.parents:
        raise RuntimeError(f"安全拦截：--dir 不能与输出 ZIP 路径重叠：{d_res} vs {z_res}")
    if r_res in d_res.parents:
        rel_in_repo = d_res.relative_to(r_res).parts
        if not rel_in_repo or rel_in_repo[0] != "dist":
            raise RuntimeError(f"安全拦截：--dir 若位于仓库内仅允许置于 dist/ 子目录，禁止指向 {d_res}")
    if abs_unres.exists():
        if not abs_unres.is_dir():
            raise RuntimeError(f"安全拦截：--dir 指向已有非目录文件：{abs_unres}")
        if any(abs_unres.iterdir()):
            raise RuntimeError(f"安全拦截：--dir 目标目录非空，拒绝自动清空删除原文件：{abs_unres}（请改用全新空目录）")
    return d_res


def collect_web_skill_files(repo_root: Path) -> list[tuple[str, bytes]]:
    _assert_no_symlink_in_path_chain(repo_root, "repo")
    skill_md_fp = repo_root / "SKILL.md"
    _assert_no_symlink_in_relpath(repo_root, "SKILL.md")
    if not skill_md_fp.is_file():
        raise FileNotFoundError(f"未在仓库根目录找到 SKILL.md：{repo_root}")

    assets_dir = repo_root / "assets"
    if _is_symlink_or_junction(assets_dir):
        raise RuntimeError("安全拦截：assets/ 不能为符号链接或目录联接")
    refs_dir = repo_root / "references"
    if _is_symlink_or_junction(refs_dir):
        raise RuntimeError("安全拦截：references/ 不能为符号链接或目录联接")

    # Pre-check ALL release files & directories for symlinks/junctions and rename collisions BEFORE importing handoff_lib!
    rename_targets_ci = {v.casefold(): k for k, v in RENAME_MAP.items()}
    for sub_dir_name in ("assets", "references"):
        sub_dir = repo_root / sub_dir_name
        if not sub_dir.is_dir():
            continue
        for entry in sorted(sub_dir.iterdir()):
            rel_e = f"{sub_dir_name}/{entry.name}"
            if any(rel_e == pref.rstrip("/") or rel_e.startswith(pref) for pref in EXCLUDED_REL_PREFIXES):
                continue
            if entry.name in EXCLUDED_FILENAMES or entry.name == "__pycache__":
                continue
            if _is_symlink_or_junction(entry):
                raise RuntimeError(f"安全拦截：禁止在发布目录中存在符号链接或目录联接 {rel_e}")
            if rel_e.casefold() in rename_targets_ci:
                src_orig = rename_targets_ci[rel_e.casefold()]
                if (repo_root / src_orig).exists():
                    raise RuntimeError(f"打包目标重名冲突：{rel_e} 与改名后的 {src_orig} -> {RENAME_MAP[src_orig]} 冲突")

    for s_name in CORE_SCRIPTS:
        _assert_no_symlink_in_relpath(repo_root, f"assets/{s_name}")
        s_fp = assets_dir / s_name
        if not s_fp.is_file():
            raise RuntimeError(f"缺失核心治理脚本：assets/{s_name}")
    _assert_no_symlink_in_relpath(repo_root, "assets/协作规矩.md")

    sys.path.insert(0, str(assets_dir))
    import handoff_lib as hl  # type: ignore

    ok, msg = hl.verify_rules_file(assets_dir / hl.RULES_FILENAME, hl.__version__)
    if not ok:
        raise RuntimeError(f"协作规矩.md 哈希或版本校验未通过：{msg}")

    for s_name in CORE_SCRIPTS:
        s_fp = assets_dir / s_name
        s_txt = s_fp.read_bytes().decode("utf-8-sig")
        m_ver = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", s_txt, re.M)
        if not m_ver or m_ver.group(1) != hl.__version__:
            found_v = m_ver.group(1) if m_ver else "未声明"
            raise RuntimeError(f"脚本版本不一致：assets/{s_name} 版本为 {found_v}，期望与 handoff_lib 一致（{hl.__version__}）")
        if "sys.dont_write_bytecode = True" not in s_txt:
            raise RuntimeError(f"脚本缺少 sys.dont_write_bytecode = True：assets/{s_name}")

    release_rel_paths = [
        "SKILL.md",
        *(f"assets/{fn}" for fn in sorted(RELEASE_ASSET_FILES)),
        *(f"references/{fn}" for fn in sorted(RELEASE_REFERENCE_FILES)),
    ]

    collected: dict[str, bytes] = {}
    seen_dest_ci: dict[str, str] = {}
    for rel in release_rel_paths:
        _assert_no_symlink_in_relpath(repo_root, rel)
        p = repo_root / rel
        if not p.is_file():
            continue
        dest_rel = RENAME_MAP.get(rel, rel)
        dest_ci = dest_rel.casefold()
        if dest_ci in seen_dest_ci:
            raise RuntimeError(f"打包目标重名冲突：{rel} 与 {seen_dest_ci[dest_ci]} 均映射到 {dest_rel}")
        seen_dest_ci[dest_ci] = rel

        raw = p.read_bytes()
        # Normalize text files to UTF-8 LF for deterministic cross-OS packaging
        if p.suffix.lower() in (".md", ".py", ".txt", ".json", ".mdc") or p.name == ".cursorrules":
            text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            for label, pat in SCANNER_TRIPWIRE_PATTERNS:
                if pat.search(text):
                    raise RuntimeError(f"安全扫描预警：{dest_rel} 命中敏感模式 {label}，请核查后再打包")
            raw = text.encode("utf-8")
        collected[dest_rel] = raw

    required = {
        "SKILL.md",
        *(f"assets/{fn}" for fn in CORE_SCRIPTS),
        "assets/协作规矩.md",
        "references/gemini_drive_bridge.md",
    }
    missing = sorted(required - set(collected.keys()))
    if missing:
        raise RuntimeError(f"打包缺失核心文件：{', '.join(missing)}")

    return sorted(collected.items(), key=lambda item: item[0])


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="一键导出干净的 Gemini Web multi-agent-project 技能包")
    parser.add_argument("repo", nargs="?", default=".", help="技能仓库根目录（默认当前目录）")
    parser.add_argument(
        "-o",
        "--output",
        default="dist/multi-agent-project-gemini-web.zip",
        help="输出 ZIP 路径（默认 dist/multi-agent-project-gemini-web.zip）",
    )
    parser.add_argument("--dir", dest="out_dir", help="可选：同时导出解压态技能目录（目标必须不存在或为空目录）")
    args = parser.parse_args(argv)

    raw_repo = Path(args.repo)
    raw_out_zip = Path(args.output)
    d_root: Optional[Path] = None
    try:
        _assert_no_symlink_in_path_chain(raw_repo, "repo")
        repo_root = raw_repo.expanduser().resolve()
        out_zip = _validate_safe_output_zip(raw_out_zip, repo_root)
        if args.out_dir:
            d_root = _validate_safe_export_dir(Path(args.out_dir), repo_root, out_zip)
        items = collect_web_skill_files(repo_root)
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    out_zip.parent.mkdir(parents=True, exist_ok=True)

    total_bytes = 0
    fd, tmp_zip = tempfile.mkstemp(dir=str(out_zip.parent), prefix=f".{out_zip.name}.", suffix=".tmp")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel_p, data in items:
                total_bytes += len(data)
                zf.writestr(rel_p, data)
        os.replace(tmp_zip, out_zip)
    except BaseException:
        try:
            os.unlink(tmp_zip)
        except OSError:
            pass
        raise

    if d_root is not None:
        d_root.parent.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(tempfile.mkdtemp(dir=str(d_root.parent), prefix=".pack_gemini_web_stage_"))
        try:
            for rel_p, data in items:
                fp = stage_dir / rel_p
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(data)
            written_cnt = sum(1 for p in stage_dir.rglob("*") if p.is_file())
            if written_cnt != len(items):
                raise RuntimeError(f"导出目录核对失败：写入 {written_cnt} 个文件 != 清单 {len(items)} 个")
            if d_root.exists():
                d_root.rmdir()  # only succeeds if still strictly empty
            shutil.move(str(stage_dir), str(d_root))
        except BaseException:
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise

    zip_kb = out_zip.stat().st_size / 1024.0
    raw_kb = total_bytes / 1024.0
    print(f"已生成 Gemini Web 技能包：{out_zip}（共 {len(items)} 个文件，原文 {raw_kb:.1f} KB，压缩后 {zip_kb:.1f} KB，洁净扫描通过）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
