#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""handoff_lib.py — multi-agent-project 共享 Markdown 块级解析与日期/配置工具库（纯标准库）

先把一篇 Markdown 切成带类型的块：
  - heading       标题（含层级 1–6 与行内代码标注）
  - list_item     列表项（含顶层续行、缩进列数、勾选框）
  - table_row     表格行（含单元格切分与分隔行标记）
  - fenced_code   围栏代码块（``` 或 ~~~；单趟 CommonMark 语义，未闭合围栏以 is_closed=False 延至文末，不泄出内部示例）
  - indented_code 缩进代码块（4 空格或 Tab 顶层代码块）
  - html_comment  HTML 注释块（单行或多行 <!-- ... -->）
  - html_raw      原始 HTML 块（CommonMark Type-1: pre/script/style/textarea 及 Type-3/4/5）
  - paragraph     普通段落（含引用行 > ...）
行内反引号代码段以 InlineSpan(kind="code") 单独标出。
"""
from __future__ import annotations

import fnmatch
import hashlib
import html
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence

sys.dont_write_bytecode = True

__version__ = "0.6.1"

DATE_RE = re.compile(r"(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)")
FLEX_DATE_TOKEN_RE = re.compile(
    r"(?<!\d)(20\d{2})(?:([-/.])(\d{1,2})\2(\d{1,2})(?![-/.]?\d)|\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日)"
)
HEADING_DATE_START_RE = re.compile(
    r"^[\[（(【]?\s*20\d{2}(?:([-/.])\d{1,2}\1\d{1,2}(?![-/.]?\d)|\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)"
)
DATE_PLACEHOLDER_RE = re.compile(r"YYYY[-/.]MM[-/.]DD|YYYY\s*年\s*MM\s*月\s*DD\s*日", re.I)
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_HTML1_OPEN_RE = re.compile(r"^ {0,3}<(script|style|pre|textarea)(?:[ \t>]|$)", re.I)
_HTML3_OPEN_RE = re.compile(r"^ {0,3}<\?")
_HTML4_OPEN_RE = re.compile(r"^ {0,3}<![A-Za-z]")
_HTML5_OPEN_RE = re.compile(r"^ {0,3}<!\[CDATA\[")
_NON_CONTENT_BLOCK_KINDS = ("fenced_code", "indented_code", "html_comment", "html_raw")
HEAD_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|[ \t]*)$")
# 有意的不对称兼容：仅任务卡“##进度回写”兼容无空格存量旧卡；STATUS 的“##Handoff”无空格按 CommonMark 不识别为标题。
NO_SPACE_PROGRESS_HEAD_RE = re.compile(r"^ {0,3}(#{2,3})(进度回写.*)$")
LIST_ITEM_RE = re.compile(r"^([ \t]*)([-*+]|\d+[.)])(?:[ \t]+(.*)|[ \t]*)$")
CHECKBOX_PREFIX_RE = re.compile(r"^\[([ xX]?)\](.*)$")
PROMPT_TITLE_RE = re.compile(r"(?:📋|提示词)")
STATE_RE = re.compile(r"🟠|⬜|⏳|🟡|🔵|✅|⛔|🗄|⏸")
CARD_STATE_LINE_RE = re.compile(r"^(?:[-*+][ \t]+)?\**状态\**[ \t]*[:：]\**(.*)$")
CLOSED = ("✅", "🗄")
PAUSED = ("⏸",)
SELF_CHECK_OK_TYPES = ("格式整理", "数据与出图")

PLACEHOLDER_SPAN_RE = re.compile(
    r"【\s*(?:待填|TODO|fill)(?:[^【】\n]|【[^【】\n]*】)*】"
    r"|【[^【】\n]*TODO\s*】"
    r"|\[\s*(?:待填|TODO|fill)\b(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]"
    r"|<\s*(?:待填|TODO|fill)\b(?:[^<>\n]|<[^<>\n]*>)*>"
    r"|YYYY[-/.]MM[-/.]DD"
    r"|YYYY\s*年\s*MM\s*月\s*DD\s*日",
    re.I,
)
_INLINE_DATE_EXPR = r"20\d{2}(?:[-/.]\d{1,2}[-/.]\d{1,2}|\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)"
BARE_DATE_EXAMPLE_RE = re.compile(
    rf"(?:(?:例|示例)\s*[:：]?\s*T[0-9A-Za-z]+\s*进行中|e\.g\.[,\s:]*T[0-9A-Za-z]+\s+in\s+progress)"
    rf"(?:\s*(?:[（(][^）)\n]*[）)]|{_INLINE_DATE_EXPR}))?"
    rf"|(?:最近完成的事，带日期[。，,\s]*)?(?:例|示例|e\.g\.)\s*[:：,]?\s*{_INLINE_DATE_EXPR}"
    r"(?:\s*[:：]?\s*(?:数据集\s*X|Dataset\s*X)[^\n；;。）)]*)?",
    re.I,
)
PLACEHOLDER_RE = re.compile(
    r"【待填|【TODO|TODO】|\[TODO\b|<TODO\b|YYYY-MM-DD|<fill|\[fill|<待填|\[待填"
    r"|例\s*T3\s*进行中"
    r"|第一个动作，精确到文件/命令"
    r"|无\s*/\s*等用户确认\s*X\s*/\s*等数据下载"
    r"|e\.g\.\s*T3\s+in\s+progress"
    r"|first\s+action,\s*precise\s+to\s+file/command"
    r"|None\s*/\s*waiting\s+for\s+user\s+to\s+confirm\s+X",
    re.I,
)
STATUS_TEMPLATE_PROMPT_RE = re.compile(
    r"工具【】\s*/\s*模型【】"
    r"|【新增/修改/删除了哪些文件"
    r"|【跑过的命令与结果原文摘要"
    r"|【明确未做项"
    r"|【风险、UNKNOWN"
    r"|【3\s*行描述当前阶段】"
    r"|【只写本轮必须交接的数字"
    r"|【1\s*行当前依赖/阻塞",
    re.I,
)
STATUS_FIELD_PLACEHOLDER_RE = re.compile(
    r"【待填|【TODO|TODO】|\[TODO\b|<TODO\b|<fill|\[fill|<待填|\[待填"
    r"|工具【】\s*/\s*模型【】"
    r"|【新增/修改/删除了哪些文件"
    r"|【跑过的命令与结果原文摘要"
    r"|【明确未做项"
    r"|【风险、UNKNOWN"
    r"|【3\s*行描述当前阶段】"
    r"|【只写本轮必须交接的数字"
    r"|【1\s*行当前依赖/阻塞",
    re.I,
)
EMPTY_TLDR_FIELD_RE = re.compile(
    r"^>?\s*[-*+]\s*\**(?:当前阶段|下一步|阻塞|Current\s+stage|Next\s+step|Blockers?)\**\s*[:：]\s*(?:TODO|TBD|待填)?\s*$",
    re.I,
)
HANDOFF_INNER_HEAD_RE = re.compile(
    r"^(?:[-*+]|\d+[.、)])?\s*[\*【\[]*(?:谁做的|改了什么|怎么验证|没做什么|不确定处)"
)
HANDOFF_SECTIONS = (
    ("改了什么", re.compile(r"^\s*>?\s*(?:[-*+]|\d+[.)]|#{2,6})?\s*[\*【\[]*改了什么")),
    ("怎么验证的", re.compile(r"^\s*>?\s*(?:[-*+]|\d+[.)]|#{2,6})?\s*[\*【\[]*怎么验证")),
    ("没做什么", re.compile(r"^\s*>?\s*(?:[-*+]|\d+[.)]|#{2,6})?\s*[\*【\[]*没做什么")),
    ("不确定处", re.compile(r"^\s*>?\s*(?:[-*+]|\d+[.)]|#{2,6})?\s*[\*【\[]*不确定处")),
)
SLASH_CARDS_RE = re.compile(r"(?<![A-Za-z0-9-])([A-Za-z]+\d+)([A-Za-z](?:/[A-Za-z])+)(?![A-Za-z0-9-])")
GENERIC_TASK_RE = re.compile(r"(?<![A-Za-z0-9-])[Tt]\d+[A-Za-z0-9-]*(?![A-Za-z0-9-])")
CLAUSE_SEP_RE = re.compile(r"[、，,;；|]")
DECISION_ID_RE = re.compile(r"[A-Za-z]+-\d+[A-Za-z0-9]*|[A-Za-z]+\d+[A-Za-z0-9]*")
EMPTY_CELL_VALUES = {"", "-", "--", "---", "—", "——", "–", "无", "none", "n/a", "/"}


# =====================================================================
# File & EOL Helpers
# =====================================================================


def detect_eol(raw_bytes: bytes) -> str:
    crlf = raw_bytes.count(b"\r\n")
    bare_lf = raw_bytes.count(b"\n") - crlf
    return "\r\n" if crlf > bare_lf else "\n"


def read_utf8_and_eol(path: Path) -> tuple[str, str]:
    raw_bytes = path.read_bytes()
    return raw_bytes.decode("utf-8-sig"), detect_eol(raw_bytes)


def read_utf8(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return ""


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    pre_replace_check: Optional[Callable[[], None]] = None,
) -> None:
    """Atomically write bytes via a same-directory temp file + flush/fsync + close + optional pre_replace_check
    + os.replace; closes fd and unlinks temp file on any failure."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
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
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        if pre_replace_check is not None:
            pre_replace_check()
        os.replace(tmp_name, path)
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


def write_with_eol(path: Path, text: str, eol: str) -> None:
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    out = norm.replace("\n", "\r\n") if eol == "\r\n" else norm
    atomic_write_bytes(path, out.encode("utf-8"))


def is_symlink_or_junction(p: Path) -> bool:
    """Detect POSIX/Windows symlinks AND Windows NTFS directory junctions (IO_REPARSE_TAG_MOUNT_POINT)."""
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


def assert_no_symlink_under_root(root: Path, rel_path: str) -> tuple[Optional[Path], str]:
    """Check every path component from `root` along `rel_path` BEFORE `.resolve()` to block symlinks/junctions."""
    root_res = root.resolve()
    cur = root
    for part in rel_path.split("/"):
        if not part:
            continue
        cur = cur / part
        if is_symlink_or_junction(cur):
            return None, f"安全拦截：路径含符号链接或目录联接 {cur.relative_to(root).as_posix()!r}"
    try:
        res = cur.resolve()
        res.relative_to(root_res)
    except ValueError:
        return None, f"安全拦截：路径解析后越出项目根 {rel_path!r}"
    return res, ""


STATUS_LOCK_FILENAME = ".status_append.lock"
STATUS_TXN_FILENAME = ".archive_status.txn.json"
STATUS_BAK_FILENAME = ".archive_status.arch.bak"


@dataclass
class StatusLockHandle:
    """Kernel-backed cooperative file lock handle; OS auto-releases lock immediately on hard process exit (os._exit / SIGKILL)."""
    path: Path
    fd: Optional[int]
    backend: str

    def __fspath__(self) -> str:
        return str(self.path)


def _try_acquire_os_lock(lock_fp: Path) -> Optional[StatusLockHandle]:
    """Non-blocking kernel-backed exclusive file lock attempt. Returns StatusLockHandle on success or None if contended."""
    flags = os.O_CREAT | os.O_RDWR
    try:
        fd = os.open(str(lock_fp), flags, 0o644)
    except (FileNotFoundError, PermissionError, OSError):
        return None
    if os.name == "nt":
        import msvcrt

        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            return None
        if is_symlink_or_junction(lock_fp):
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
            raise RuntimeError(f"安全拦截：锁文件为符号链接或目录联接 {lock_fp}")
        return StatusLockHandle(path=lock_fp, fd=fd, backend="msvcrt")
    else:
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            try:
                os.close(fd)
            except OSError:
                pass
            return None
        # Verify locked fd still refers to the live directory entry (prevents POSIX unlink-lock race)
        try:
            st_fd = os.fstat(fd)
            st_path = os.lstat(lock_fp)
            if is_symlink_or_junction(lock_fp):
                raise RuntimeError(f"安全拦截：锁文件为符号链接 {lock_fp}")
            if (st_fd.st_dev, st_fd.st_ino) != (st_path.st_dev, st_path.st_ino):
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass
                return None
        except FileNotFoundError:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
            return None
        except BaseException:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        return StatusLockHandle(path=lock_fp, fd=fd, backend="flock")


def acquire_status_lock(
    root: Path,
    cfg: "HandoffConfig",
    *,
    timeout: float = 5.0,
    poll_interval: float = 0.05,
) -> tuple[StatusLockHandle, bool]:
    """Acquire workspace-scoped kernel-backed cooperative lock shared by STATUS.md controlled append and archiving.
    Held open for the full critical section; OS automatically releases on crash / os._exit without stale lock deadlocks.
    Returns (lock_handle, parent_existed_before)."""
    _, drop_sym_err = assert_no_symlink_under_root(root, cfg.cloud_drop_dir)
    if drop_sym_err:
        raise RuntimeError(drop_sym_err)
    lock_dir = root / cfg.cloud_drop_dir
    existed_before = lock_dir.exists()
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_fp = lock_dir / STATUS_LOCK_FILENAME
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        _, drop_sym_err = assert_no_symlink_under_root(root, cfg.cloud_drop_dir)
        if drop_sym_err:
            raise RuntimeError(drop_sym_err)
        if is_symlink_or_junction(lock_fp):
            raise RuntimeError(f"安全拦截：锁文件为符号链接或目录联接 {lock_fp}")
        try:
            lock_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        handle = _try_acquire_os_lock(lock_fp)
        if handle is not None:
            return handle, existed_before
        if time.monotonic() >= deadline:
            break
        time.sleep(poll_interval)
    raise RuntimeError(f"无法获取 STATUS.md 协同锁（{lock_fp}），请稍后重试")


def release_status_lock(
    lock_handle: Optional[StatusLockHandle | Path],
    *,
    remove_empty_parent: bool = False,
) -> None:
    if lock_handle is None:
        return
    if isinstance(lock_handle, Path):
        lock_fp = lock_handle
        try:
            if lock_fp.exists():
                lock_fp.unlink()
        except OSError:
            pass
    else:
        lock_fp = lock_handle.path
        fd = lock_handle.fd
        lock_handle.fd = None
        if fd is not None:
            if lock_handle.backend == "msvcrt":
                import msvcrt

                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass
                # Best-effort cleanup of idle lock file: on Windows, DeleteFileW is atomically rejected
                # with ERROR_SHARING_VIOLATION if any concurrent waiter holds an open handle (never deletes a live lock).
                try:
                    if lock_fp.exists():
                        lock_fp.unlink()
                except OSError:
                    pass
            else:
                import fcntl

                # On POSIX, unlink only the exact locked inode while still holding flock (waiters re-verify fstat==lstat).
                try:
                    st_fd = os.fstat(fd)
                    st_path = os.lstat(lock_fp)
                    if (st_fd.st_dev, st_fd.st_ino) == (st_path.st_dev, st_path.st_ino):
                        lock_fp.unlink()
                except OSError:
                    pass
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass
    if remove_empty_parent:
        try:
            parent = lock_fp.parent
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass


@contextmanager
def status_lock(
    root: Path,
    cfg: "HandoffConfig",
    *,
    timeout: float = 5.0,
    poll_interval: float = 0.05,
) -> Iterator[StatusLockHandle]:
    """Context manager acquiring the shared kernel-backed STATUS.md cooperative lock."""
    lock_handle, existed_before = acquire_status_lock(root, cfg, timeout=timeout, poll_interval=poll_interval)
    try:
        yield lock_handle
    finally:
        release_status_lock(lock_handle, remove_empty_parent=not existed_before)


def _safe_unlink_file(fp: Path) -> None:
    try:
        if fp.exists():
            fp.unlink()
    except OSError:
        pass


def reconcile_status_archive_txn(
    root: Path,
    cfg: "HandoffConfig",
    status_path: Path,
    *,
    dry_run: bool = False,
    allow_forward_incomplete: bool = True,
) -> Optional[dict[str, Any]]:
    """Detect and safely recover an interrupted two-file STATUS archive transaction (crash / rollback failure).
    Caller must hold `status_lock` when `dry_run=False`.
    Returns a forward-commit txn dict ONLY when `allow_forward_incomplete=True`, arch_path cannot be reverted
    (backup missing), and forward completion is safe; otherwise cleans up or raises RuntimeError fail-closed."""
    docs_root = root / cfg.docs_dir
    txn_path = docs_root / STATUS_TXN_FILENAME
    bak_path = docs_root / STATUS_BAK_FILENAME
    if not txn_path.is_file():
        return None
    try:
        txn = json.loads(txn_path.read_bytes().decode("utf-8"))
        if not isinstance(txn, dict):
            raise ValueError("事务日志顶层不是对象")
        arch_rel = str(txn["arch_rel"])
        orig_st_sha = str(txn["orig_status_sha256"])
        exp_st_sha = str(txn["expected_status_sha256"])
        orig_ar_existed = bool(txn["orig_arch_existed"])
        orig_ar_sha = txn.get("orig_arch_sha256")
        exp_ar_sha = str(txn["expected_arch_sha256"])
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(
            f"检测到损坏的未完成归档事务日志（{txn_path}：{exc}），为防重复归档已中止，请人工核对后清理"
        ) from exc

    arch_path = root / arch_rel
    try:
        cur_st_bytes: Optional[bytes] = status_path.read_bytes()
        cur_st_sha: Optional[str] = hashlib.sha256(cur_st_bytes).hexdigest()
    except FileNotFoundError:
        cur_st_bytes = None
        cur_st_sha = None
    except OSError as exc:
        raise RuntimeError(
            f"恢复未完成 STATUS 归档事务失败：无法读取 {status_path}（{exc}），已保留事务日志 {txn_path}"
        ) from exc

    try:
        cur_ar_bytes: Optional[bytes] = arch_path.read_bytes()
        cur_ar_sha: Optional[str] = hashlib.sha256(cur_ar_bytes).hexdigest()
    except FileNotFoundError:
        cur_ar_bytes = None
        cur_ar_sha = None
    except OSError as exc:
        raise RuntimeError(
            f"恢复未完成 STATUS 归档事务失败：无法读取 {arch_path}（{exc}），已保留事务日志 {txn_path}"
        ) from exc

    # Case 1: Both files already reached expected post-commit state -> cleanup journal and continue
    if cur_st_sha == exp_st_sha and cur_ar_sha == exp_ar_sha:
        if not dry_run:
            _safe_unlink_file(txn_path)
            _safe_unlink_file(bak_path)
        return None

    # Case 1b: Both files committed AND another process cleanly appended to STATUS.md afterwards -> preserve both & cleanup journal
    exp_st_stripped_len = txn.get("expected_status_stripped_len")
    exp_st_stripped_sha = txn.get("expected_status_stripped_sha256")
    if (
        cur_ar_sha == exp_ar_sha
        and cur_st_bytes is not None
        and isinstance(exp_st_stripped_len, int)
        and exp_st_stripped_len > 0
        and isinstance(exp_st_stripped_sha, str)
        and len(cur_st_bytes) > exp_st_stripped_len
        and cur_st_bytes[exp_st_stripped_len : exp_st_stripped_len + 1] in (b"\n", b"\r")
        and hashlib.sha256(cur_st_bytes[:exp_st_stripped_len]).hexdigest() == exp_st_stripped_sha
    ):
        if not dry_run:
            _safe_unlink_file(txn_path)
            _safe_unlink_file(bak_path)
        return None

    # Case 2: Neither file changed from pre-commit state -> cleanup journal and continue
    if cur_st_sha == orig_st_sha and (
        (not orig_ar_existed and cur_ar_sha is None) or (orig_ar_existed and cur_ar_sha == orig_ar_sha)
    ):
        if not dry_run:
            _safe_unlink_file(txn_path)
            _safe_unlink_file(bak_path)
        return None

    # Case 3: Interrupted half-write (archive committed, STATUS.md still original)
    if cur_st_sha == orig_st_sha and cur_ar_sha == exp_ar_sha:
        if dry_run:
            print(
                f"[DRY-RUN] 检测到上次中断的 STATUS 归档事务（{arch_rel} 已写入而 STATUS.md 仍为原值），正式运行将自动安全恢复且不重复追加。"
            )
            return None
        if not orig_ar_existed:
            arch_path.unlink()
            if arch_path.exists():
                raise RuntimeError(f"恢复上次中断归档失败：无法删除半写归档文件 {arch_path}")
            _safe_unlink_file(txn_path)
            _safe_unlink_file(bak_path)
            return None
        if bak_path.is_file():
            bak_bytes = bak_path.read_bytes()
            if orig_ar_sha is not None and hashlib.sha256(bak_bytes).hexdigest() == orig_ar_sha:
                atomic_write_bytes(arch_path, bak_bytes)
                if not arch_path.is_file() or hashlib.sha256(arch_path.read_bytes()).hexdigest() != orig_ar_sha:
                    raise RuntimeError(f"恢复上次中断归档失败：回读验真未通过 {arch_path}")
                _safe_unlink_file(txn_path)
                _safe_unlink_file(bak_path)
                return None
        if allow_forward_incomplete:
            return txn
        raise RuntimeError(
            f"检测到上次中断的 STATUS 归档事务（{txn_path}）且缺少原归档备份，请先运行 archive_status.py 完成恢复后再合入"
        )

    raise RuntimeError(
        f"检测到未完成的 STATUS 归档事务（{txn_path}），且 STATUS.md 或 {arch_rel} 已被修改至未知状态，为防重复归档或丢失数据已中止"
    )


# =====================================================================
# Configurable Directory Layout (handoff_config.json)
# =====================================================================

CONFIG_FILENAME = "handoff_config.json"
ARCHIVED_INDEX_FILENAME = "归档索引.md"
CLOUD_DROP_APPLIED_SUBDIR = "_已合入"
CLOUD_DROP_LEDGER_FILENAME = "applied_ledger.jsonl"
DEFAULT_DOCS_DIR = "文档"
DEFAULT_CARDS_DIR = "文档/任务卡"
DEFAULT_INDEX_FILE = "文档/任务卡_README.md"
DEFAULT_REVIEW_DIRS: tuple[str, ...] = ("文档", "reports")
DEFAULT_HANDOFF_MAX_CHARS = 800
HANDOFF_MAX_CHARS_MIN = 200
HANDOFF_MAX_CHARS_MAX = 5000
DEFAULT_STATUS_KEEP_BLOCKS = 5
STATUS_KEEP_BLOCKS_MIN = 1
STATUS_KEEP_BLOCKS_MAX = 500
DEFAULT_STATUS_MAX_BYTES = 15000
STATUS_MAX_BYTES_MIN = 2000
STATUS_MAX_BYTES_MAX = 500000
DEFAULT_STATUS_MIN_KEEP_BLOCKS = 2
STATUS_MIN_KEEP_BLOCKS_MIN = 1
STATUS_MIN_KEEP_BLOCKS_MAX = 50
DEFAULT_AUTO_ARCHIVE_ON_SYNC = False
DEFAULT_A003_STRICT = True
ALLOWED_CONFIG_KEYS = frozenset(
    {
        "docs_dir",
        "cards_dir",
        "index_file",
        "review_dirs",
        "handoff_max_chars",
        "custom_families",
        "archived_cards_dir",
        "board_recent_closed",
        "a002_ignore_globs",
        "cloud_drop_dir",
        "cloud_inbox_dir",
        "status_keep_blocks",
        "status_max_bytes",
        "status_min_keep_blocks",
        "auto_archive_on_sync",
        "a003_strict",
    }
)


@dataclass(frozen=True)
class HandoffConfig:
    docs_dir: str = DEFAULT_DOCS_DIR
    cards_dir: str = DEFAULT_CARDS_DIR
    index_file: str = DEFAULT_INDEX_FILE
    review_dirs: tuple[str, ...] = DEFAULT_REVIEW_DIRS
    handoff_max_chars: int = DEFAULT_HANDOFF_MAX_CHARS
    custom_families: dict[str, list[str]] = field(default_factory=dict)
    archived_cards_dir: str = ""
    board_recent_closed: int = 0
    a002_ignore_globs: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    cloud_drop_dir: str = ""
    cloud_inbox_dir: str = ""
    status_keep_blocks: int = DEFAULT_STATUS_KEEP_BLOCKS
    status_max_bytes: int = DEFAULT_STATUS_MAX_BYTES
    status_min_keep_blocks: int = DEFAULT_STATUS_MIN_KEEP_BLOCKS
    auto_archive_on_sync: bool = DEFAULT_AUTO_ARCHIVE_ON_SYNC
    a003_strict: bool = DEFAULT_A003_STRICT

    def __post_init__(self) -> None:
        if not self.archived_cards_dir:
            object.__setattr__(self, "archived_cards_dir", f"{self.cards_dir}/_归档")
        if not self.cloud_drop_dir:
            object.__setattr__(self, "cloud_drop_dir", f"{self.docs_dir}/_云端投递")


def _validate_rel_config_path(val: object) -> tuple[Optional[str], str]:
    """Validate relative path inside project root; reject non-strings, empty, absolute paths, and '..' segments."""
    if not isinstance(val, str):
        return None, "值须为非空相对路径字符串"
    raw = val.strip()
    if not raw:
        return None, "值不能为空"
    if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw) or Path(raw).is_absolute():
        return None, f"禁止使用绝对路径 {raw!r}"
    norm = raw.replace("\\", "/").strip("/")
    if not norm:
        return None, f"路径 {raw!r} 无效"
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts or ".." in parts:
        return None, f"禁止使用含 '..' 的越界路径 {raw!r}"
    return "/".join(parts), ""


def _validate_rel_glob(val: object) -> tuple[Optional[str], str]:
    """Validate relative glob pattern: non-empty str, no leading / or \\, no drive letter, no '..' segment."""
    if not isinstance(val, str):
        return None, "值须为非空相对 glob 字符串"
    raw = val.strip()
    if not raw:
        return None, "值不能为空"
    if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw):
        return None, f"禁止使用绝对路径 glob {raw!r}"
    norm = raw.replace("\\", "/")
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts or ".." in parts:
        return None, f"禁止使用含 '..' 或无效的 glob {raw!r}"
    return "/".join(parts), ""


def _validate_cloud_inbox_path(val: object) -> tuple[Optional[str], str]:
    """Validate optional cloud_inbox_dir (allows absolute paths, '~', and relative paths; rejects non-str, NUL/control chars, and '..' segments)."""
    if not isinstance(val, str):
        return None, "值须为路径字符串"
    if "\x00" in val:
        return None, "禁止路径包含 NUL 字符"
    if any(ord(ch) < 32 or ord(ch) == 127 or unicodedata.category(ch) == "Cc" for ch in val):
        return None, "禁止路径包含控制字符"
    if val == "":
        return "", ""
    raw = val.strip()
    if not raw:
        return None, "值不能为空白字符串"
    segs = [p for p in re.split(r"[/\\]+", raw) if p]
    if ".." in segs or ".." in Path(raw).parts:
        return None, f"禁止使用含 '..' 段的越界路径 {raw!r}"
    return raw, ""


def _clean_rel_path(val: object) -> Optional[str]:
    cleaned, _ = _validate_rel_config_path(val)
    return cleaned


def natural_card_sort_key(card_id: str, filename: str = "") -> tuple[object, ...]:
    """Natural sort key for card IDs (e.g. T1 < T2 < T10 < T10a), matching sync_board ordering."""
    tokens = re.findall(r"\d+|\D+", card_id)
    key_parts: list[tuple[int, object]] = [
        (0, int(tok)) if tok.isdigit() else (1, tok.casefold())
        for tok in tokens
    ]
    return (tuple(key_parts), card_id.casefold(), filename.casefold())


def glob_match_relpath(rel_posix: str, pattern: str) -> bool:
    """Pure-stdlib case-sensitive POSIX relative-path glob matcher supporting '*', '?', and '**' (including zero dirs)."""
    if not rel_posix or not pattern:
        return False
    rel_parts = [p for p in rel_posix.replace("\\", "/").split("/") if p and p != "."]
    raw_pat_parts = [p for p in pattern.replace("\\", "/").split("/") if p and p != "."]
    if not rel_parts or not raw_pat_parts:
        return False
    pat_parts: list[str] = []
    for p in raw_pat_parts:
        if p == "**" and pat_parts and pat_parts[-1] == "**":
            continue
        pat_parts.append(p)

    n_r, n_p = len(rel_parts), len(pat_parts)
    memo: dict[tuple[int, int], bool] = {}

    def _dp(ri: int, pi: int) -> bool:
        key = (ri, pi)
        if key in memo:
            return memo[key]
        if pi == n_p:
            res = ri == n_r
        elif pat_parts[pi] == "**":
            res = _dp(ri, pi + 1) or (ri < n_r and _dp(ri + 1, pi))
        elif ri < n_r and fnmatch.fnmatchcase(rel_parts[ri], pat_parts[pi]):
            res = _dp(ri + 1, pi + 1)
        else:
            res = False
        memo[key] = res
        return res

    return _dp(0, 0)


def list_pending_cloud_drops(root: Path, cfg: HandoffConfig) -> list[Path]:
    """Return sorted pending *.zip drop packages directly under root / cfg.cloud_drop_dir."""
    drop_dir = root / cfg.cloud_drop_dir
    if not drop_dir.is_dir():
        return []
    found = [
        fp
        for fp in drop_dir.glob("*.zip")
        if fp.is_file() and not fp.name.startswith(".")
    ]
    found.sort(key=lambda fp: fp.name.casefold())
    return found


def list_applied_cloud_drops(root: Path, cfg: HandoffConfig) -> list[Path]:
    """Return sorted applied *.zip drop packages under root / cfg.cloud_drop_dir / _已合入."""
    applied_dir = root / cfg.cloud_drop_dir / CLOUD_DROP_APPLIED_SUBDIR
    if not applied_dir.is_dir():
        return []
    found = [
        fp
        for fp in applied_dir.glob("*.zip")
        if fp.is_file() and not fp.name.startswith(".")
    ]
    found.sort(key=lambda fp: fp.name.casefold())
    return found


def list_archived_cards(root: Path, cfg: HandoffConfig) -> list[Path]:
    """Return sorted *.md paths under root / cfg.archived_cards_dir, excluding ARCHIVED_INDEX_FILENAME and '*复核*'."""
    arch_dir = root / cfg.archived_cards_dir
    if not arch_dir.is_dir():
        return []
    found = [
        fp
        for fp in arch_dir.glob("*.md")
        if fp.is_file() and fp.name != ARCHIVED_INDEX_FILENAME and "复核" not in fp.stem
    ]
    found.sort(key=lambda fp: natural_card_sort_key(extract_card_id(fp.stem), fp.name))
    return found


def load_handoff_config(root: Path) -> HandoffConfig:
    """Load optional <root>/handoff_config.json. Never raises; falls back to defaults with warnings."""
    cfg_path = root / CONFIG_FILENAME
    if not cfg_path.is_file():
        return HandoffConfig()

    try:
        raw = cfg_path.read_bytes().decode("utf-8-sig")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        return HandoffConfig(warnings=(f"{CONFIG_FILENAME} 解析失败（{exc}），已使用默认目录配置。",))

    if not isinstance(data, dict):
        return HandoffConfig(warnings=(f"{CONFIG_FILENAME} 顶层须为 JSON 对象，已使用默认目录配置。",))

    warns: list[str] = []
    unknown = sorted(set(data.keys()) - ALLOWED_CONFIG_KEYS)
    if unknown:
        warns.append(
            f"{CONFIG_FILENAME} 含未识别的键 {', '.join(unknown)}"
            "（仅支持 docs_dir、cards_dir、index_file、review_dirs、handoff_max_chars、"
            "custom_families、archived_cards_dir、board_recent_closed、a002_ignore_globs、cloud_drop_dir、cloud_inbox_dir、"
            "status_keep_blocks、status_max_bytes、status_min_keep_blocks、auto_archive_on_sync、a003_strict），已忽略并用默认值。"
        )

    docs_dir = DEFAULT_DOCS_DIR
    if "docs_dir" in data:
        cleaned, reason = _validate_rel_config_path(data["docs_dir"])
        if cleaned is not None:
            docs_dir = cleaned
        else:
            warns.append(f"{CONFIG_FILENAME} 键 docs_dir 无效（{reason}），已使用默认值 {DEFAULT_DOCS_DIR!r}。")

    cards_dir = DEFAULT_CARDS_DIR
    if "cards_dir" in data:
        cleaned, reason = _validate_rel_config_path(data["cards_dir"])
        if cleaned is not None:
            cards_dir = cleaned
        else:
            warns.append(f"{CONFIG_FILENAME} 键 cards_dir 无效（{reason}），已使用默认值 {DEFAULT_CARDS_DIR!r}。")

    index_file = DEFAULT_INDEX_FILE
    if "index_file" in data:
        cleaned, reason = _validate_rel_config_path(data["index_file"])
        if cleaned is not None:
            index_file = cleaned
        else:
            warns.append(f"{CONFIG_FILENAME} 键 index_file 无效（{reason}），已使用默认值 {DEFAULT_INDEX_FILE!r}。")

    review_dirs = DEFAULT_REVIEW_DIRS
    if "review_dirs" in data:
        rv = data["review_dirs"]
        if not isinstance(rv, list) or not rv:
            warns.append(f"{CONFIG_FILENAME} 键 review_dirs 须为非空字符串列表，已使用默认值 {list(DEFAULT_REVIEW_DIRS)!r}。")
        else:
            cleaned_rv: list[str] = []
            bad_reasons: list[str] = []
            for item in rv:
                c_item, r_item = _validate_rel_config_path(item)
                if c_item is None:
                    bad_reasons.append(r_item)
                else:
                    cleaned_rv.append(c_item)
            if bad_reasons:
                warns.append(
                    f"{CONFIG_FILENAME} 键 review_dirs 含非法路径（{'；'.join(bad_reasons)}），已使用默认值 {list(DEFAULT_REVIEW_DIRS)!r}。"
                )
            else:
                review_dirs = tuple(cleaned_rv)

    handoff_max_chars = DEFAULT_HANDOFF_MAX_CHARS
    if "handoff_max_chars" in data:
        hmc = data["handoff_max_chars"]
        if isinstance(hmc, bool) or not isinstance(hmc, int) or not (HANDOFF_MAX_CHARS_MIN <= hmc <= HANDOFF_MAX_CHARS_MAX):
            warns.append(
                f"{CONFIG_FILENAME} 键 handoff_max_chars 须为 {HANDOFF_MAX_CHARS_MIN}–{HANDOFF_MAX_CHARS_MAX} 之间的整数，已使用默认值 {DEFAULT_HANDOFF_MAX_CHARS}。"
            )
        else:
            handoff_max_chars = hmc

    custom_families: dict[str, list[str]] = {}
    if "custom_families" in data:
        raw_cf = data["custom_families"]
        if not isinstance(raw_cf, dict):
            warns.append(f"{CONFIG_FILENAME} 键 custom_families 须为 JSON 对象（规范家族名 -> 别名列表），已忽略。")
        else:
            for raw_k, raw_aliases in raw_cf.items():
                canon_k, k_err = _validate_custom_family_key(raw_k)
                if canon_k is None:
                    warns.append(f"{CONFIG_FILENAME} custom_families 键 {raw_k!r} 无效（{k_err}），已跳过。")
                    continue
                if k_err:
                    warns.append(f"{CONFIG_FILENAME} custom_families {k_err}。")
                if not isinstance(raw_aliases, list):
                    warns.append(f"{CONFIG_FILENAME} custom_families[{canon_k!r}] 须为字符串列表，已跳过。")
                    continue
                valid_aliases: list[str] = []
                seen_aliases: set[str] = set()
                for raw_a in raw_aliases:
                    clean_a, a_err = _validate_custom_family_alias(raw_a, target_canon=canon_k)
                    if clean_a is None:
                        warns.append(
                            f"{CONFIG_FILENAME} custom_families[{canon_k!r}] 别名 {raw_a!r} 无效（{a_err}），已忽略。"
                        )
                        continue
                    ak = clean_a.casefold()
                    if ak not in seen_aliases:
                        seen_aliases.add(ak)
                        valid_aliases.append(clean_a)
                if not valid_aliases:
                    warns.append(
                        f"{CONFIG_FILENAME} custom_families[{canon_k!r}] 无有效别名（0 条），已跳过该家族注册。"
                    )
                    continue
                if canon_k in custom_families:
                    existing_cf = {x.casefold() for x in custom_families[canon_k]}
                    for a in valid_aliases:
                        if a.casefold() not in existing_cf:
                            custom_families[canon_k].append(a)
                            existing_cf.add(a.casefold())
                else:
                    custom_families[canon_k] = valid_aliases

    default_archived = f"{cards_dir}/_归档"
    archived_cards_dir = default_archived
    if "archived_cards_dir" in data:
        cleaned, reason = _validate_rel_config_path(data["archived_cards_dir"])
        if cleaned is None:
            warns.append(
                f"{CONFIG_FILENAME} 键 archived_cards_dir 无效（{reason}），已使用默认值 {default_archived!r}。"
            )
        elif cleaned == cards_dir or cards_dir.startswith(cleaned + "/"):
            warns.append(
                f"{CONFIG_FILENAME} 键 archived_cards_dir（{cleaned!r}）不能与 cards_dir（{cards_dir!r}）相同或为其上级目录，已使用默认值 {default_archived!r}。"
            )
        elif cleaned == docs_dir:
            warns.append(
                f"{CONFIG_FILENAME} 键 archived_cards_dir（{cleaned!r}）不能与 docs_dir（{docs_dir!r}）相同，已使用默认值 {default_archived!r}。"
            )
        else:
            archived_cards_dir = cleaned

    board_recent_closed = 0
    if "board_recent_closed" in data:
        brc = data["board_recent_closed"]
        if isinstance(brc, bool) or not isinstance(brc, int) or brc < 0:
            warns.append(f"{CONFIG_FILENAME} 键 board_recent_closed 须为非负整数（>= 0），已使用默认值 0。")
        else:
            board_recent_closed = brc

    a002_ignore_globs: tuple[str, ...] = ()
    if "a002_ignore_globs" in data:
        raw_globs = data["a002_ignore_globs"]
        if not isinstance(raw_globs, list):
            warns.append(f"{CONFIG_FILENAME} 键 a002_ignore_globs 须为相对 glob 字符串列表，已使用默认值 []。")
        else:
            cleaned_globs: list[str] = []
            for item in raw_globs:
                c_g, r_g = _validate_rel_glob(item)
                if c_g is None:
                    warns.append(f"{CONFIG_FILENAME} a002_ignore_globs 项 {item!r} 无效（{r_g}），已跳过。")
                elif c_g not in cleaned_globs:
                    cleaned_globs.append(c_g)
            a002_ignore_globs = tuple(cleaned_globs)

    def _ci_eq_or_ancestor(cand: str, target: str) -> bool:
        c = cand.casefold().rstrip("/")
        t = target.casefold().rstrip("/")
        return c == t or t.startswith(c + "/")

    def _ci_overlaps(cand: str, target: str) -> bool:
        c = cand.casefold().rstrip("/")
        t = target.casefold().rstrip("/")
        return c == t or t.startswith(c + "/") or c.startswith(t + "/")

    def _cloud_drop_conflict_reason(cand: str) -> str:
        if _ci_eq_or_ancestor(cand, docs_dir):
            return "不能与 docs_dir 相同（含大小写忽略）或为其上级目录"
        if _ci_overlaps(cand, cards_dir):
            return "不能与 cards_dir 重叠（相同、上级或下级目录）"
        if _ci_overlaps(cand, archived_cards_dir):
            return "不能与 archived_cards_dir 重叠（相同、上级或下级目录）"
        return ""

    default_cloud_drop = f"{docs_dir}/_云端投递"
    safe_fallback_cloud_drop = default_cloud_drop
    if _cloud_drop_conflict_reason(safe_fallback_cloud_drop):
        for fb in (f"{docs_dir}/_云端投递箱", "_云端投递", "_云端投递箱"):
            if not _cloud_drop_conflict_reason(fb):
                safe_fallback_cloud_drop = fb
                break

    cloud_drop_dir = safe_fallback_cloud_drop
    if "cloud_drop_dir" in data:
        cleaned, reason = _validate_rel_config_path(data["cloud_drop_dir"])
        if cleaned is None:
            warns.append(
                f"{CONFIG_FILENAME} 键 cloud_drop_dir 无效（{reason}），已使用默认值 {safe_fallback_cloud_drop!r}。"
            )
        else:
            c_reason = _cloud_drop_conflict_reason(cleaned)
            if c_reason:
                warns.append(
                    f"{CONFIG_FILENAME} 键 cloud_drop_dir（{cleaned!r}）{c_reason}，已使用默认值 {safe_fallback_cloud_drop!r}。"
                )
            else:
                cloud_drop_dir = cleaned
    elif safe_fallback_cloud_drop != default_cloud_drop:
        warns.append(
            f"{CONFIG_FILENAME} 默认 cloud_drop_dir（{default_cloud_drop!r}）与 cards_dir/archived_cards_dir 重叠，"
            f"已自动回退为 {safe_fallback_cloud_drop!r}。"
        )

    cloud_inbox_dir = ""
    if "cloud_inbox_dir" in data:
        cleaned_inbox, inbox_reason = _validate_cloud_inbox_path(data["cloud_inbox_dir"])
        if cleaned_inbox is None:
            warns.append(
                f"{CONFIG_FILENAME} 键 cloud_inbox_dir 无效（{inbox_reason}），已使用默认值 ''。"
            )
        else:
            cloud_inbox_dir = cleaned_inbox

    status_keep_blocks = DEFAULT_STATUS_KEEP_BLOCKS
    if "status_keep_blocks" in data:
        skb = data["status_keep_blocks"]
        if (
            isinstance(skb, bool)
            or not isinstance(skb, int)
            or not (STATUS_KEEP_BLOCKS_MIN <= skb <= STATUS_KEEP_BLOCKS_MAX)
        ):
            warns.append(
                f"{CONFIG_FILENAME} 键 status_keep_blocks 须为 {STATUS_KEEP_BLOCKS_MIN}–{STATUS_KEEP_BLOCKS_MAX} 之间的整数，"
                f"已使用默认值 {DEFAULT_STATUS_KEEP_BLOCKS}。"
            )
        else:
            status_keep_blocks = skb

    status_max_bytes = DEFAULT_STATUS_MAX_BYTES
    if "status_max_bytes" in data:
        smb = data["status_max_bytes"]
        if (
            isinstance(smb, bool)
            or not isinstance(smb, int)
            or not (smb == 0 or (STATUS_MAX_BYTES_MIN <= smb <= STATUS_MAX_BYTES_MAX))
        ):
            warns.append(
                f"{CONFIG_FILENAME} 键 status_max_bytes 须为 0（关闭字节阈值）或 {STATUS_MAX_BYTES_MIN}–{STATUS_MAX_BYTES_MAX} 之间的整数，"
                f"已使用默认值 {DEFAULT_STATUS_MAX_BYTES}。"
            )
        else:
            status_max_bytes = smb

    status_min_keep_blocks = DEFAULT_STATUS_MIN_KEEP_BLOCKS
    if "status_min_keep_blocks" in data:
        smk = data["status_min_keep_blocks"]
        if (
            isinstance(smk, bool)
            or not isinstance(smk, int)
            or not (STATUS_MIN_KEEP_BLOCKS_MIN <= smk <= STATUS_MIN_KEEP_BLOCKS_MAX)
        ):
            warns.append(
                f"{CONFIG_FILENAME} 键 status_min_keep_blocks 须为 {STATUS_MIN_KEEP_BLOCKS_MIN}–{STATUS_MIN_KEEP_BLOCKS_MAX} 之间的整数，"
                f"已使用默认值 {DEFAULT_STATUS_MIN_KEEP_BLOCKS}。"
            )
        else:
            status_min_keep_blocks = smk

    auto_archive_on_sync = DEFAULT_AUTO_ARCHIVE_ON_SYNC
    if "auto_archive_on_sync" in data:
        aas = data["auto_archive_on_sync"]
        if not isinstance(aas, bool):
            warns.append(
                f"{CONFIG_FILENAME} 键 auto_archive_on_sync 须为布尔值（true/false），已使用默认值 false。"
            )
        else:
            auto_archive_on_sync = aas

    a003_strict = DEFAULT_A003_STRICT
    if "a003_strict" in data:
        a3s = data["a003_strict"]
        if not isinstance(a3s, bool):
            warns.append(
                f"{CONFIG_FILENAME} 键 a003_strict 须为布尔值（true/false），已使用默认值 true。"
            )
        else:
            a003_strict = a3s

    return HandoffConfig(
        docs_dir=docs_dir,
        cards_dir=cards_dir,
        index_file=index_file,
        review_dirs=review_dirs,
        handoff_max_chars=handoff_max_chars,
        custom_families=custom_families,
        archived_cards_dir=archived_cards_dir,
        board_recent_closed=board_recent_closed,
        a002_ignore_globs=a002_ignore_globs,
        warnings=tuple(warns),
        cloud_drop_dir=cloud_drop_dir,
        cloud_inbox_dir=cloud_inbox_dir,
        status_keep_blocks=status_keep_blocks,
        status_max_bytes=status_max_bytes,
        status_min_keep_blocks=status_min_keep_blocks,
        auto_archive_on_sync=auto_archive_on_sync,
        a003_strict=a003_strict,
    )


# =====================================================================
# Inline & Block AST
# =====================================================================


@dataclass(frozen=True)
class InlineSpan:
    kind: str  # "text" | "code" | "comment"
    raw: str
    content: str


@dataclass(frozen=True)
class Block:
    kind: str  # "heading" | "list_item" | "table_row" | "fenced_code" | "indented_code" | "html_comment" | "html_raw" | "paragraph"
    start_line: int
    end_line: int
    lines: tuple[str, ...]
    line_inlines: tuple[tuple[InlineSpan, ...], ...] = ()
    level: int = 0
    title: str = ""
    indent: int = 0
    bullet: str = ""
    checkbox: Optional[str] = None
    cells: tuple[str, ...] = ()
    is_separator: bool = False
    is_closed: bool = True

    @property
    def raw_text(self) -> str:
        return "\n".join(self.lines)

    def visible_lines(self, include_code: bool = True) -> list[str]:
        out: list[str] = []
        for spans in self.line_inlines:
            parts: list[str] = []
            for sp in spans:
                if sp.kind == "comment":
                    parts.append(" ")
                elif sp.kind == "code":
                    if include_code:
                        parts.append(sp.raw)
                else:
                    parts.append(sp.raw)
            out.append("".join(parts))
        return out

    def visible_text(self, include_code: bool = True) -> str:
        return "\n".join(self.visible_lines(include_code=include_code))

    def non_code_text(self) -> str:
        return self.visible_text(include_code=False)


@dataclass(frozen=True)
class ParsedDoc:
    lines: tuple[str, ...]
    blocks: tuple[Block, ...]
    unclosed_comment_zones: tuple[tuple[int, int, int, bool], ...] = ()


def parse_inlines(text: str) -> tuple[InlineSpan, ...]:
    """Tokenize a single line into InlineSpan('text' | 'code'), following CommonMark backtick matching."""
    if "`" not in text:
        return (InlineSpan("text", text, text),) if text else ()
    spans: list[InlineSpan] = []
    n = len(text)
    pos = 0
    text_start = 0
    while pos < n:
        if text[pos] != "`":
            pos += 1
            continue
        run_end = pos
        while run_end < n and text[run_end] == "`":
            run_end += 1
        tick_len = run_end - pos
        # Search for matching exact-length closing backtick run
        search_pos = run_end
        close_start = -1
        while search_pos < n:
            idx = text.find("`", search_pos)
            if idx == -1:
                break
            c_end = idx
            while c_end < n and text[c_end] == "`":
                c_end += 1
            if c_end - idx == tick_len:
                close_start = idx
                break
            search_pos = c_end
        if close_start != -1:
            if pos > text_start:
                raw_txt = text[text_start:pos]
                spans.append(InlineSpan("text", raw_txt, raw_txt))
            raw_code = text[pos : close_start + tick_len]
            inner = text[run_end:close_start]
            spans.append(InlineSpan("code", raw_code, inner))
            pos = close_start + tick_len
            text_start = pos
        else:
            pos = run_end
    if text_start < n:
        raw_txt = text[text_start:]
        spans.append(InlineSpan("text", raw_txt, raw_txt))
    return tuple(spans)


def _col_indent(line: str) -> int:
    col = 0
    for ch in line:
        if ch == " ":
            col += 1
        elif ch == "\t":
            col += 4 - (col % 4)
        else:
            break
    return col


def _is_closing_fence_line(line: str, fence_char: str, fence_len: int) -> bool:
    """CommonMark §4.5 closing code fence: 0-3 leading spaces, >=fence_len chars, only ASCII spaces/tabs trailing."""
    m = FENCE_RE.match(line)
    if not m:
        return False
    tok, tail = m.group(1), m.group(2)
    return tok[0] == fence_char and len(tok) >= fence_len and (not tail or all(ch in (" ", "\t") for ch in tail))


def _find_closing_fence(lines: list[str], open_idx: int, fence_char: str, fence_len: int) -> Optional[int]:
    for j in range(open_idx + 1, len(lines)):
        if _is_closing_fence_line(lines[j], fence_char, fence_len):
            return j
    return None


def _split_table_cells(spans: tuple[InlineSpan, ...]) -> tuple[str, ...]:
    """Split a Markdown table row into stripped cell strings, ignoring `|` inside inline code and `\\|`."""
    # Reconstruct visible text with inline-code pipes masked
    buf: list[str] = []
    code_pipes: list[str] = []
    for sp in spans:
        if sp.kind == "comment":
            buf.append(" ")
        elif sp.kind == "code":
            idx = len(code_pipes)
            code_pipes.append(sp.raw)
            buf.append(f"\x01CODE{idx}\x01")
        else:
            buf.append(sp.raw)
    joined = "".join(buf).strip().replace(r"\|", "\x00")
    if joined.startswith("|"):
        joined = joined[1:]
    if joined.endswith("|"):
        joined = joined[:-1]
    cells: list[str] = []
    for raw_c in joined.split("|"):
        restored = raw_c.replace("\x00", "|")
        for idx, raw_code in enumerate(code_pipes):
            restored = restored.replace(f"\x01CODE{idx}\x01", raw_code)
        cells.append(restored.strip())
    return tuple(cells)


def _has_closing_comment_ahead(lines: list[str], after_line: int) -> bool:
    for k in range(after_line + 1, len(lines)):
        if "-->" in lines[k]:
            return True
    return False


def _tokenize_line_with_comments(
    lines: list[str],
    line_idx: int,
    in_comment: bool,
    last_comment_close: Optional[int] = None,
) -> tuple[tuple[InlineSpan, ...], bool, Optional[int]]:
    """Tokenize a non-fenced line with inline-code precedence, <!--> empty comments, and unclosed <!-- tracking."""
    line = lines[line_idx]
    spans: list[InlineSpan] = []
    pos = 0
    n_ln = len(line)
    unclosed_col: Optional[int] = None

    if in_comment:
        end_idx = line.find("-->")
        if end_idx == -1:
            return (InlineSpan("comment", line, line),), True, None
        spans.append(InlineSpan("comment", line[: end_idx + 3], line[:end_idx]))
        pos = end_idx + 3
        in_comment = False

    while pos < n_ln:
        bt_idx = line.find("`", pos)
        cm_idx = line.find("<!--", pos)

        if bt_idx == -1 and cm_idx == -1:
            raw_txt = line[pos:]
            spans.append(InlineSpan("text", raw_txt, raw_txt))
            break

        if bt_idx != -1 and (cm_idx == -1 or bt_idx < cm_idx):
            if bt_idx > pos:
                raw_txt = line[pos:bt_idx]
                spans.append(InlineSpan("text", raw_txt, raw_txt))
            run_end = bt_idx
            while run_end < n_ln and line[run_end] == "`":
                run_end += 1
            tick_len = run_end - bt_idx
            search_pos = run_end
            close_start = -1
            while search_pos < n_ln:
                idx = line.find("`", search_pos)
                if idx == -1:
                    break
                c_end = idx
                while c_end < n_ln and line[c_end] == "`":
                    c_end += 1
                if c_end - idx == tick_len:
                    close_start = idx
                    break
                search_pos = c_end
            if close_start != -1:
                raw_code = line[bt_idx : close_start + tick_len]
                inner = line[run_end:close_start]
                spans.append(InlineSpan("code", raw_code, inner))
                pos = close_start + tick_len
            else:
                raw_ticks = line[bt_idx:run_end]
                spans.append(InlineSpan("text", raw_ticks, raw_ticks))
                pos = run_end
            continue

        # cm_idx != -1 and comes before any backtick
        if cm_idx > pos:
            raw_txt = line[pos:cm_idx]
            spans.append(InlineSpan("text", raw_txt, raw_txt))

        bs_cnt = 0
        bs_k = cm_idx - 1
        while bs_k >= 0 and line[bs_k] == "\\":
            bs_cnt += 1
            bs_k -= 1
        if bs_cnt % 2 == 1:
            spans.append(InlineSpan("text", "<!--", "<!--"))
            pos = cm_idx + 4
            continue

        if line.startswith("<!-->", cm_idx):
            spans.append(InlineSpan("comment", "<!-->", ""))
            pos = cm_idx + 5
            continue
        if line.startswith("<!--->", cm_idx):
            spans.append(InlineSpan("comment", "<!--->", ""))
            pos = cm_idx + 6
            continue

        end_idx = line.find("-->", cm_idx + 4)
        if end_idx != -1:
            spans.append(InlineSpan("comment", line[cm_idx : end_idx + 3], line[cm_idx + 4 : end_idx]))
            pos = end_idx + 3
            continue

        has_close_ahead = (
            (last_comment_close > line_idx)
            if last_comment_close is not None
            else _has_closing_comment_ahead(lines, line_idx)
        )
        if has_close_ahead:
            spans.append(InlineSpan("comment", line[cm_idx:], line[cm_idx + 4 :]))
            in_comment = True
            break

        # Unclosed '<!--' with no closing '-->' anywhere ahead -> treat as literal text so legacy body stays readable,
        # while recording the offset so reviewer identity and prompt fences reject content inside the ambiguity zone.
        if unclosed_col is None:
            unclosed_col = cm_idx
        spans.append(InlineSpan("text", "<!--", "<!--"))
        pos = cm_idx + 4

    return tuple(spans), in_comment, unclosed_col


_BQ_STEP_RE = re.compile(r"^ {0,3}>[ \t]?")


def _parse_bq_depth_hl(line: str) -> tuple[int, str]:
    """Strip CommonMark blockquote prefixes (`^ {0,3}>[ \\t]?`) and return `(depth, remaining_inner)`."""
    depth = 0
    rest = line
    while True:
        m = _BQ_STEP_RE.match(rest)
        if not m:
            break
        depth += 1
        rest = rest[m.end() :]
    return depth, rest


def _line_unclosed_comment_cutoff(
    doc: ParsedDoc,
    line_idx: int,
    *,
    min_inline_line: Optional[int] = None,
) -> Optional[int]:
    """Return char offset where an unclosed `<!--` ambiguity zone begins on `line_idx` (0 if shadowed from an earlier line), or None.

    When ``min_inline_line`` is given, inline mid-line unclosed ``<!--`` occurrences from earlier sections
    (``s_ln < min_inline_line`` with ``not is_block_start``) are ignored so legacy prose typos in earlier
    sections do not invalidate later prompt sections, while standalone block-start ``<!--`` openers and any
    unclosed ``<!--`` inside the section still apply strictly.
    """
    cutoff: Optional[int] = None
    for s_ln, s_col, e_ln, is_block_start in doc.unclosed_comment_zones:
        if min_inline_line is not None and not is_block_start and s_ln < min_inline_line:
            continue
        if s_ln < line_idx < e_ln:
            return 0
        if line_idx == s_ln:
            if cutoff is None or s_col < cutoff:
                cutoff = s_col
    return cutoff


def _line_visible_excluding_unclosed_comment(
    doc: ParsedDoc,
    line_idx: int,
    spans: tuple[InlineSpan, ...],
) -> str:
    """Return visible text on `line_idx` excluding closed comments and any text inside an unclosed `<!--` ambiguity zone."""
    cutoff = _line_unclosed_comment_cutoff(doc, line_idx)
    if cutoff is None:
        return "".join(sp.raw for sp in spans if sp.kind != "comment")
    if cutoff == 0:
        return ""
    parts: list[str] = []
    raw_pos = 0
    for sp in spans:
        sp_start = raw_pos
        sp_end = raw_pos + len(sp.raw)
        raw_pos = sp_end
        if sp_start >= cutoff:
            break
        if sp.kind == "comment":
            continue
        if sp_end <= cutoff:
            parts.append(sp.raw)
        else:
            parts.append(sp.raw[: cutoff - sp_start])
            break
    return "".join(parts)


def _spans_visible_str(spans: tuple[InlineSpan, ...]) -> str:
    return "".join(" " if sp.kind == "comment" else sp.raw for sp in spans)


def _is_pure_comment_spans(spans: tuple[InlineSpan, ...]) -> bool:
    has_comment = any(sp.kind == "comment" for sp in spans)
    if not has_comment:
        return False
    return all(sp.kind == "comment" or not sp.raw.strip() for sp in spans)


def parse_markdown(text: str, *, strip_comments: Optional[bool] = None) -> ParsedDoc:
    """Parse a Markdown document into typed Block objects with inline code & comment spans."""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    n = len(lines)
    blocks: list[Block] = []
    do_comments = True if strip_comments is None else strip_comments

    # Pass 1: single-pass O(N) tracking of fenced code blocks (closed & unclosed), raw HTML blocks
    # (CommonMark Type-1 pre/script/style/textarea and Type-3/4/5), and comment/inline tokenization.
    special_ranges: dict[int, tuple[int, str, bool]] = {}
    idx = 0
    in_comment = False
    line_spans: list[Optional[tuple[InlineSpan, ...]]] = [None] * n
    unclosed_candidates: list[tuple[int, int]] = []
    last_comment_close = max((k for k, line_txt in enumerate(lines) if "-->" in line_txt), default=-1) if do_comments else -1

    while idx < n:
        ln = lines[idx]
        if not in_comment:
            fm = FENCE_RE.match(ln)
            if fm and (fm.group(1)[0] == "~" or "`" not in fm.group(2)):
                f_char = fm.group(1)[0]
                f_len = len(fm.group(1))
                close_idx = _find_closing_fence(lines, idx, f_char, f_len)
                if close_idx is not None:
                    special_ranges[idx] = (close_idx + 1, "fenced_code", True)
                    idx = close_idx + 1
                else:
                    special_ranges[idx] = (n, "fenced_code", False)
                    idx = n
                continue

            m_html1 = _HTML1_OPEN_RE.match(ln)
            if m_html1:
                tag = m_html1.group(1).lower()
                close_re = re.compile(rf"</{tag}[ \t]*>", re.I)
                if close_re.search(ln[m_html1.end() :]):
                    special_ranges[idx] = (idx + 1, "html_raw", True)
                    idx += 1
                    continue
                close_idx = None
                for j in range(idx + 1, n):
                    if close_re.search(lines[j]):
                        close_idx = j
                        break
                if close_idx is not None:
                    special_ranges[idx] = (close_idx + 1, "html_raw", True)
                    idx = close_idx + 1
                else:
                    special_ranges[idx] = (n, "html_raw", False)
                    idx = n
                continue

            m_html_seq = None
            close_seq = ""
            for rx, cseq in (
                (_HTML3_OPEN_RE, "?>"),
                (_HTML4_OPEN_RE, ">"),
                (_HTML5_OPEN_RE, "]]>"),
            ):
                m_try = rx.match(ln)
                if m_try:
                    m_html_seq = m_try
                    close_seq = cseq
                    break
            if m_html_seq is not None:
                if close_seq in ln[m_html_seq.end() :]:
                    special_ranges[idx] = (idx + 1, "html_raw", True)
                    idx += 1
                    continue
                close_idx = None
                for j in range(idx + 1, n):
                    if close_seq in lines[j]:
                        close_idx = j
                        break
                if close_idx is not None:
                    special_ranges[idx] = (close_idx + 1, "html_raw", True)
                    idx = close_idx + 1
                else:
                    special_ranges[idx] = (n, "html_raw", False)
                    idx = n
                continue

        if do_comments:
            spans, in_comment, unclosed_col = _tokenize_line_with_comments(lines, idx, in_comment, last_comment_close)
            if unclosed_col is not None:
                unclosed_candidates.append((idx, unclosed_col))
        else:
            spans = parse_inlines(ln)
        line_spans[idx] = spans
        idx += 1

    # Pass 2: group lines into typed blocks
    i = 0
    while i < n:
        if i in special_ranges:
            end_i, sp_kind, sp_closed = special_ranges[i]
            blocks.append(
                Block(
                    kind=sp_kind,
                    start_line=i,
                    end_line=end_i,
                    lines=tuple(lines[i:end_i]),
                    is_closed=sp_closed,
                )
            )
            i = end_i
            continue

        spans = line_spans[i] or ()
        if _is_pure_comment_spans(spans):
            j = i + 1
            while j < n and j not in special_ranges and _is_pure_comment_spans(line_spans[j] or ()):
                j += 1
            blocks.append(
                Block(
                    kind="html_comment",
                    start_line=i,
                    end_line=j,
                    lines=tuple(lines[i:j]),
                    line_inlines=tuple(line_spans[k] or () for k in range(i, j)),
                )
            )
            i = j
            continue

        vis = _spans_visible_str(spans)
        if not vis.strip():
            i += 1
            continue

        # Table row (supports optional indentation so indented tables remain table_row)
        if vis.lstrip().startswith("|"):
            cells = _split_table_cells(spans)
            is_sep = bool(cells) and all(re.fullmatch(r"[:\-\s]*", c) for c in cells)
            blocks.append(
                Block(
                    kind="table_row",
                    start_line=i,
                    end_line=i + 1,
                    lines=(lines[i],),
                    line_inlines=(spans,),
                    indent=_col_indent(vis),
                    cells=cells,
                    is_separator=is_sep,
                )
            )
            i += 1
            continue

        col = _col_indent(vis)
        # Indented code block (>= 4 columns at block start)
        if col >= 4:
            j = i + 1
            while j < n and j not in special_ranges:
                sp_j = line_spans[j] or ()
                if _is_pure_comment_spans(sp_j):
                    break
                vis_j = _spans_visible_str(sp_j)
                if not vis_j.strip():
                    # Keep blank line inside indented_code only if followed by another >=4-indented line
                    k = j + 1
                    while k < n and k not in special_ranges and not _spans_visible_str(line_spans[k] or ()).strip():
                        if _is_pure_comment_spans(line_spans[k] or ()):
                            break
                        k += 1
                    if (
                        k < n
                        and k not in special_ranges
                        and not _is_pure_comment_spans(line_spans[k] or ())
                        and _col_indent(_spans_visible_str(line_spans[k] or ())) >= 4
                        and not _spans_visible_str(line_spans[k] or ()).lstrip().startswith("|")
                    ):
                        j = k + 1
                        continue
                    break
                if _col_indent(vis_j) >= 4 and not vis_j.lstrip().startswith("|"):
                    j += 1
                else:
                    break
            blocks.append(
                Block(
                    kind="indented_code",
                    start_line=i,
                    end_line=j,
                    lines=tuple(lines[i:j]),
                    line_inlines=tuple(line_spans[k] or () for k in range(i, j)),
                    indent=col,
                )
            )
            i = j
            continue

        # Heading (ATX H1-H6, plus no-space ##进度回写 compatibility)
        hm = HEAD_RE.match(vis) or NO_SPACE_PROGRESS_HEAD_RE.match(vis)
        if hm:
            lvl = len(hm.group(1))
            raw_title = (hm.group(2) or "").strip()
            blocks.append(
                Block(
                    kind="heading",
                    start_line=i,
                    end_line=i + 1,
                    lines=(lines[i],),
                    line_inlines=(parse_inlines(raw_title),),
                    level=lvl,
                    title=raw_title,
                    indent=col,
                )
            )
            i += 1
            continue

        # List item (with continuation lines for top-level list items)
        lm = LIST_ITEM_RE.match(vis)
        if lm:
            bullet = lm.group(2)
            rest = lm.group(3) or ""
            cb_m = CHECKBOX_PREFIX_RE.match(rest) if bullet in ("-", "*", "+") else None
            checkbox = cb_m.group(1) if cb_m else None
            j = i + 1
            if col == 0:
                while j < n and j not in special_ranges:
                    sp_j = line_spans[j] or ()
                    if _is_pure_comment_spans(sp_j):
                        break
                    vis_j = _spans_visible_str(sp_j)
                    if not vis_j.strip():
                        # Look ahead past blank lines for indented continuation (<4 cols; >=4 after blank is indented_code)
                        k = j + 1
                        while k < n and k not in special_ranges:
                            sp_k = line_spans[k] or ()
                            if _is_pure_comment_spans(sp_k) or _spans_visible_str(sp_k).strip():
                                break
                            k += 1
                        if k < n and k not in special_ranges and not _is_pure_comment_spans(line_spans[k] or ()):
                            vis_k = _spans_visible_str(line_spans[k] or ())
                            col_k = _col_indent(vis_k)
                            if 0 < col_k < 4 and not HEAD_RE.match(vis_k) and not vis_k.lstrip().startswith("|"):
                                j = k + 1
                                continue
                        break
                    col_j = _col_indent(vis_j)
                    if col_j > 0 and not HEAD_RE.match(vis_j) and not vis_j.lstrip().startswith("|"):
                        j += 1
                    else:
                        break
            blocks.append(
                Block(
                    kind="list_item",
                    start_line=i,
                    end_line=j,
                    lines=tuple(lines[i:j]),
                    line_inlines=tuple(line_spans[k] or () for k in range(i, j)),
                    indent=col,
                    bullet=bullet,
                    checkbox=checkbox,
                )
            )
            i = j
            continue

        # Ordinary paragraph (consecutive plain/blockquote lines)
        j = i + 1
        while j < n and j not in special_ranges:
            sp_j = line_spans[j] or ()
            if _is_pure_comment_spans(sp_j):
                break
            vis_j = _spans_visible_str(sp_j)
            if not vis_j.strip():
                break
            col_j = _col_indent(vis_j)
            if (
                col_j >= 4
                or vis_j.lstrip().startswith("|")
                or HEAD_RE.match(vis_j)
                or NO_SPACE_PROGRESS_HEAD_RE.match(vis_j)
                or LIST_ITEM_RE.match(vis_j)
            ):
                break
            j += 1
        blocks.append(
            Block(
                kind="paragraph",
                start_line=i,
                end_line=j,
                lines=tuple(lines[i:j]),
                line_inlines=tuple(line_spans[k] or () for k in range(i, j)),
                indent=col,
            )
        )
        i = j

    unclosed_zones: list[tuple[int, int, int, bool]] = []
    if unclosed_candidates:
        code_or_raw_lines: set[int] = set()
        for blk in blocks:
            if blk.kind in ("fenced_code", "html_raw", "indented_code"):
                code_or_raw_lines.update(range(blk.start_line, blk.end_line))
        block_eof_covered_from: Optional[int] = None
        for u_ln, u_col in unclosed_candidates:
            if u_ln in code_or_raw_lines:
                continue
            if block_eof_covered_from is not None and u_ln > block_eof_covered_from:
                break
            bq_depth, bq_inner = _parse_bq_depth_hl(lines[u_ln])
            prefix_len = len(lines[u_ln]) - len(bq_inner)
            lead_sp = len(bq_inner) - len(bq_inner.lstrip(" "))
            is_block_start = (
                lead_sp <= 3
                and bq_inner[lead_sp:].startswith("<!--")
                and u_col == prefix_len + lead_sp
            )
            if bq_depth > 0 and is_block_start:
                end_ln = n
                for j in range(u_ln + 1, n):
                    if _parse_bq_depth_hl(lines[j])[0] < bq_depth:
                        end_ln = j
                        break
            else:
                end_ln = n
                if is_block_start and block_eof_covered_from is None:
                    block_eof_covered_from = u_ln
            unclosed_zones.append((u_ln, u_col, end_ln, is_block_start))

    return ParsedDoc(lines=tuple(lines), blocks=tuple(blocks), unclosed_comment_zones=tuple(unclosed_zones))


# =====================================================================
# Shared Date & Placeholder Helpers
# =====================================================================


def strip_placeholder_spans(text: str) -> str:
    """Remove inline placeholder spans and bare template example dates while keeping surrounding text."""
    cleaned = PLACEHOLDER_SPAN_RE.sub(" ", text)
    return BARE_DATE_EXAMPLE_RE.sub(" ", cleaned)


def scan_dates(text: str) -> tuple[list[date], list[str]]:
    """Return (valid_calendar_dates, invalid_date_tokens) supporting -, /, ., and 年月日."""
    valid: list[date] = []
    invalid: list[str] = []
    for m in FLEX_DATE_TOKEN_RE.finditer(text):
        year = int(m.group(1))
        if m.group(3) is not None:
            month, day = int(m.group(3)), int(m.group(4))
        else:
            month, day = int(m.group(5)), int(m.group(6))
        try:
            valid.append(date(year, month, day))
        except ValueError:
            invalid.append(m.group(0).strip())
    return valid, invalid


def extract_dates(text: str, today: date) -> list[date]:
    valid, _ = scan_dates(text)
    return [d for d in valid if d <= today]


def latest_date(text: str, today: date) -> Optional[date]:
    found = extract_dates(text, today)
    return max(found) if found else None


# =====================================================================
# Section Slicing & Thin Pointer Check
# =====================================================================


def find_section_range(doc: ParsedDoc, number: str, titles: set[str]) -> Optional[tuple[int, int, Block]]:
    """Find level-2 section matching `number` (e.g. '3', '4', '5') or exact title in `titles`."""
    esc = re.escape(number)
    num_re = re.compile(rf"^{esc}(?:\.(?!\d)|\s|$)")
    start_block: Optional[Block] = None
    for b in doc.blocks:
        if b.kind == "heading" and b.level == 2:
            if start_block is None:
                if num_re.match(b.title) or b.title in titles:
                    start_block = b
            else:
                return start_block.start_line, b.start_line, start_block
    if start_block is not None:
        return start_block.start_line, len(doc.lines), start_block
    return None


def extract_section_blocks(doc: ParsedDoc, number: str, titles: set[str]) -> list[Block]:
    rng = find_section_range(doc, number, titles)
    if rng is None:
        return []
    s, e, _ = rng
    return [b for b in doc.blocks if s <= b.start_line and b.end_line <= e]


def section(text: str, number: str, titles: set[str]) -> str:
    """Level-2 section raw slice up to the next level-2 heading."""
    doc = parse_markdown(text)
    rng = find_section_range(doc, number, titles)
    if rng is None:
        return ""
    s, e, _ = rng
    return "\n".join(doc.lines[s:e])


def non_code_blocks_text(blocks: list[Block], *, include_inline_code: bool = True) -> str:
    return "\n".join(
        b.visible_text(include_code=include_inline_code)
        for b in blocks
        if b.kind not in _NON_CONTENT_BLOCK_KINDS
    )


def pointer_ok(text: str) -> bool:
    if "AGENTS.md" not in text:
        return False
    doc = parse_markdown(text)
    positive_import = any(
        ln.strip() == "@AGENTS.md"
        for b in doc.blocks
        if b.kind not in _NON_CONTENT_BLOCK_KINDS
        for ln in b.visible_lines(include_code=False)
    )
    visible_all = "\n".join(b.raw_text for b in doc.blocks if b.kind not in ("html_comment", "html_raw")) or text
    positive = positive_import or bool(
        re.search(
            r"(?is)(?:see|read|先读|以|权威入口|authoritative|scope\s+root|project\s+root|line\s+root)[^\n]{0,180}AGENTS\.md"
            r"|AGENTS\.md[^\n]{0,180}(?:权威|authoritative|先读|read|scope\s+root|project\s+root|line\s+root)",
            visible_all,
        )
    )
    negative = re.search(
        r"(?is)(?:不存在|没有|不要|never\s+(?:read|use|follow))[^\n]{0,60}AGENTS\.md"
        r"|AGENTS\.md[^\n]{0,30}(?:已?废弃|已?弃用|不再使用|deprecated|no\s+longer)",
        visible_all,
    )
    return bool(positive and not negative)


# =====================================================================
# Entrypoint 1: 取卡面状态 (Card Progress & State Parsing)
# =====================================================================


CARD_ID_RE = re.compile(r"^[Tt]\d+[A-Za-z]*$")
_CARD_ID_TOKEN = r"[Tt]\d+[A-Za-z]*(?![A-Za-z0-9])"


def is_valid_card_id(cid: str) -> bool:
    """True iff `cid` matches 'T + digits + optional letter suffix' (e.g. T1, T12a, T10h)."""
    return bool(cid and CARD_ID_RE.fullmatch(cid.strip()))


def extract_card_id(stem: str) -> str:
    if "_" in stem:
        return stem.split("_")[0]
    m = re.match(rf"^({_CARD_ID_TOKEN})", stem)
    return m.group(1) if m else stem


def extract_valid_card_id(stem: str) -> str:
    """Return valid card ID ('T' + digits + optional letter suffix) from filename stem, or '' if absent."""
    cand = extract_card_id(stem).strip()
    return cand if is_valid_card_id(cand) else ""


def collect_active_card_ids(root: Path, cfg: HandoffConfig) -> list[str]:
    """Return card IDs of active task cards (parsed state present and not in ✅/🗄️/⏸️) under cards_dir."""
    cards_dir = root / cfg.cards_dir
    if not cards_dir.is_dir():
        return []
    out: list[str] = []
    seen: set[str] = set()
    for fp in sorted(cards_dir.glob("*.md")):
        if "复核" in fp.stem:
            continue
        st = parse_card_state(read_utf8(fp))
        if st is None or st in CLOSED or st in PAUSED:
            continue
        cid = extract_card_id(fp.stem)
        if cid and cid.upper() not in seen:
            seen.add(cid.upper())
            out.append(cid)
    return out


def block_mentions_active_card(seg: str, active_cids: list[str]) -> bool:
    """True when a handoff segment's heading mentions any active card ID (including T12a/b slash groups)."""
    if not active_cids:
        return False
    seg_doc = parse_markdown(seg)
    if not seg_doc.blocks or seg_doc.blocks[0].kind != "heading":
        head_text = seg.splitlines()[0] if seg.splitlines() else ""
    else:
        head_text = seg_doc.blocks[0].visible_text(include_code=True)
    active_upper = {c.upper() for c in active_cids}
    for m in SLASH_CARDS_RE.finditer(head_text):
        base = m.group(1)
        for ch in m.group(2).split("/"):
            if f"{base}{ch}".upper() in active_upper:
                return True
    for cid in active_cids:
        if re.search(rf"(?<![A-Za-z0-9-]){re.escape(cid)}(?![A-Za-z0-9-])", head_text, re.I):
            return True
    return False


def extract_progress_blocks(doc: ParsedDoc) -> list[Block]:
    """Return content blocks inside the '## 进度回写' or '### 进度回写' section of a task card."""
    start_idx: Optional[int] = None
    start_lvl = 2
    for idx, b in enumerate(doc.blocks):
        if b.kind == "heading" and b.level in (2, 3) and b.title.startswith("进度回写"):
            start_idx = idx
            start_lvl = b.level
            break
    if start_idx is None:
        return []
    out: list[Block] = []
    for b in doc.blocks[start_idx + 1 :]:
        if b.kind == "heading" and b.level <= start_lvl:
            break
        out.append(b)
    return out


def parse_card_state(text: str) -> Optional[str]:
    """Extract card state emoji from top-level 状态 line inside 进度回写 section.
    Note: Only top-level unordered list items (-/*/+ 状态：...) or bare lines containing a valid
    state emoji are recognized; ordered lists (1. 状态：), table cells, or emoji-less words return None."""
    doc = parse_markdown(text, strip_comments=True)
    for b in extract_progress_blocks(doc):
        if b.kind == "list_item":
            if b.indent != 0:
                continue
            candidates = [(b.line_inlines[0], b.visible_lines(include_code=False)[0], b.visible_lines(include_code=True)[0])]
        elif b.kind == "paragraph":
            candidates = list(
                zip(
                    b.line_inlines,
                    b.visible_lines(include_code=False),
                    b.visible_lines(include_code=True),
                )
            )
        else:
            continue

        for _, non_code_ln, with_code_ln in candidates:
            if not non_code_ln or non_code_ln[0] in (" ", "\t", ">"):
                continue
            m = CARD_STATE_LINE_RE.match(non_code_ln)
            if m:
                mark = STATE_RE.search(m.group(1))
                if not mark:
                    m_full = CARD_STATE_LINE_RE.match(with_code_ln)
                    if m_full:
                        mark = STATE_RE.search(m_full.group(1))
                return mark.group(0) if mark else None
    return None


_REVIEWER_PREFIX_RE_SRC = (
    r"(?:(?:[一二三四五六七八九十\d]{1,2}审|初审|复审|终审|盲审|跨家族|[Rr]\d{1,2})"
    r"(?:[ \t]*[-－][ \t]*|[ \t]+)?)"
)
_PROGRESS_BARE_ROW_RE = re.compile(
    r"^\*{0,2}(?:状态|执行方"
    rf"|{_REVIEWER_PREFIX_RE_SRC}?\*{{0,2}}复核方(?:\*{{0,2}}[ \t]*(?:（[^（）\n]{{1,24}}）|\([^()\n]{{1,24}}\)|【[^【】\n]{{1,24}}】|\[[^\[\]\n]{{1,24}}\]|[RrvV]?\d{{1,2}}))?"
    r"|主控收口)\*{0,2}[ \t]*[:：]"
)


def extract_card_progress_rows(text: str) -> list[tuple[str, int, str]]:
    """Return [(field_label, char_len, stripped_line), ...] for bullet and bare top-level field rows in 进度回写."""
    doc = parse_markdown(text, strip_comments=True)
    rows: list[tuple[str, int, str]] = []
    for b in extract_progress_blocks(doc):
        if b.kind == "list_item" and b.bullet in ("-", "*", "+"):
            for offset, (spans, ln) in enumerate(zip(b.line_inlines, b.visible_lines(include_code=True))):
                if re.match(r"^\s*[-*+]\s", ln):
                    s = ln.strip()
                    if _REVIEWER_LINE_RE.match(s):
                        s = _line_visible_excluding_unclosed_comment(doc, b.start_line + offset, spans).strip()
                        if not s or not _REVIEWER_LINE_RE.match(s):
                            continue
                    label = re.split(r"[:：]", s.lstrip("-*+ "))[0].replace("*", "").strip()[:16]
                    rows.append((label, len(s), s))
        elif b.kind == "paragraph":
            for offset, (raw_ln, spans, vis_ln) in enumerate(
                zip(b.lines, b.line_inlines, b.visible_lines(include_code=True))
            ):
                if not raw_ln or raw_ln[0] in (" ", "\t", ">"):
                    continue
                s = vis_ln.strip()
                if not s or s.startswith(">"):
                    continue
                if _PROGRESS_BARE_ROW_RE.match(s):
                    if _REVIEWER_LINE_RE.match(s):
                        s = _line_visible_excluding_unclosed_comment(doc, b.start_line + offset, spans).strip()
                        if not s or not _REVIEWER_LINE_RE.match(s):
                            continue
                    label = re.split(r"[:：]", s)[0].replace("*", "").strip()[:16]
                    rows.append((label, len(s), s))
    return rows


_PURE_PLACEHOLDER_ROLE_RE = re.compile(
    r"^(?:(?:暂)?未(?:开始|触发|复核|分配|派发?)|待(?:触发|复核|启动|派发?|分配|执行|填|定)"
    r"|按需(?:触发|复核)?|视情况(?:触发|复核)?|可选(?:触发|复核)?|暂无)"
    r"(?:[（(][^）)\n]{0,24}[）)])?$",
    re.I,
)
_REAL_CONCLUSION_RE = re.compile(
    r"(?:结论\s*[:：]?\s*(?:【|\(|\[)?\s*(?:PASS|NEEDS_FIX|通过|退回)|(?<![A-Za-z0-9_])(?:PASS|NEEDS_FIX)(?![A-Za-z0-9_]))",
    re.I,
)


def _check_single_role_rest(role_rest: str, role_label: str) -> tuple[bool, bool, str]:
    """Check one role row's 工具/模型/家族. Returns (is_filled, is_pure_placeholder, detail_msg)."""
    def _clean_val(v: str) -> str:
        s = strip_placeholder_spans(v).strip(" \t*—–-:：;；,，。/|.·()（）[]【】<>")
        if not s or PLACEHOLDER_RE.search(v):
            return ""
        return s

    fields = ("工具", "模型", "家族")
    if any(k in role_rest for k in fields):
        missing: list[str] = []
        vals: list[str] = []
        for k in fields:
            m_brk = re.search(rf"{k}\s*[:：]?\s*【([^【】]*)】", role_rest)
            if not m_brk:
                m_brk = re.search(rf"{k}\s*[:：]?\s*\[([^\[\]]*)\]", role_rest)
            if not m_brk:
                m_brk = re.search(rf"{k}\s*[:：]?\s*[（(]([^（）()]*)[）)]", role_rest)
            if m_brk is not None:
                val = _clean_val(m_brk.group(1))
            else:
                m_kv = re.search(rf"{k}\s*[:：]?\s*([^/；;，,|｜）)\n【\[\(（]+)", role_rest)
                val = _clean_val(m_kv.group(1)) if m_kv else ""
            if not val:
                missing.append(k)
            else:
                vals.append(f"{k}={val}")
        if missing:
            is_ph = (len(vals) == 0) and not _REAL_CONCLUSION_RE.search(role_rest)
            return False, is_ph, f"{role_label}未填：{'、'.join(missing)}"
        return True, False, " / ".join(vals)

    # Fallback: slash-separated 'Tool / Model / Family' without explicit labels
    head_clause = re.split(r"[；;]", role_rest)[0]
    parts = [_clean_val(p) for p in head_clause.split("/")]
    parts = [p for p in parts if p]
    if len(parts) >= 3:
        return True, False, " / ".join(parts[:3])

    cleaned_whole = strip_placeholder_spans(role_rest).strip(" \t\u3000*—–-:：;；,，。/|.·()（）[]【】<>`'\"")
    is_ph = (
        not cleaned_whole
        or cleaned_whole.lower() in _EMPTY_FAMILY_TOKENS
        or bool(_PURE_PLACEHOLDER_ROLE_RE.match(cleaned_whole))
    )
    return False, is_ph, f"{role_label}未填全工具/模型/家族"


def check_card_role_identity(text: str, role: str) -> tuple[bool, str]:
    """Check inside 进度回写 that the role's own line(s) ('执行方' or '复核方') have 工具/模型/家族 filled."""
    role_label = "执行方" if role == "executor" else "复核方"
    rests = _extract_progress_role_rests(text, role)
    if not rests:
        return False, f"缺少“{role_label}”行"

    if role == "executor":
        ok, _, msg = _check_single_role_rest(rests[0], role_label)
        return ok, msg

    filled_msgs: list[str] = []
    partial_errs: list[str] = []
    placeholder_errs: list[str] = []
    for rest in rests:
        ok, is_ph, msg = _check_single_role_rest(rest, role_label)
        if ok:
            filled_msgs.append(msg)
        elif is_ph:
            placeholder_errs.append(msg)
        else:
            partial_errs.append(msg)

    if partial_errs:
        return False, "；".join(partial_errs)
    if filled_msgs:
        return True, "；".join(filled_msgs)
    return False, placeholder_errs[0]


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
_UNKNOWN_FAMILY_TOKENS = frozenset({"unknown", "未知", "不明"})
_EMPTY_FAMILY_TOKENS = {"", "unknown", "无", "未填", "待填", "略", "n/a", "na", "none", "-", "—", "--", "tbd", "todo"}
_BLANK_ONLY_FAMILY_TOKENS = _EMPTY_FAMILY_TOKENS - {"unknown"}
_FAMILY_STRIP_CHARS = " \t\u3000—–-:：;；,，。/|.·()（）[]【】<>`'\""
_FAMILY_FORBIDDEN_CHARS_RE = re.compile(r"[+＋、,，/;；&|｜()（）\[\]【】<>`'\"\r\n]")
CANONICAL_FAMILIES: tuple[str, ...] = (
    "Google",
    "Anthropic",
    "OpenAI",
    "Cognition",
    "DeepSeek",
    "GLM",
    "Moonshot",
    "Alibaba",
    "xAI",
    "MiniMax",
    "Xiaomi",
    "Mistral",
    "Meta",
    "Cohere",
)
_BUILTIN_FAMILY_CASEFOLD: dict[str, str] = {c.casefold(): c for c in CANONICAL_FAMILIES}
_FAMILY_ALIAS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("DeepSeek", re.compile(r"(?:deepseek|深度求索)", re.I)),
    ("Anthropic", re.compile(r"(?:anthropic|claude|\bopus\b|\bsonnet\b|\bhaiku\b)", re.I)),
    ("Google", re.compile(r"(?:google|deepmind|gemini|gemma|\bpalm\b)", re.I)),
    ("OpenAI", re.compile(r"(?:openai|chatgpt|codex|\bgpt(?:[-_.\s]?\d|\b)|\bo[134](?:[-_.\s]|$|\b))", re.I)),
    ("Cognition", re.compile(r"(?:cognition|devin|\bswe(?:[-_.]?\d|\b))", re.I)),
    ("GLM", re.compile(r"(?:\bglm\b|glm[-_.\s]?\d|智谱|zhipu|chatglm|bigmodel)", re.I)),
    ("Moonshot", re.compile(r"(?:moonshot|kimi|月之暗面)", re.I)),
    ("Alibaba", re.compile(r"(?:alibaba|qwen|通义|千问|阿里|aliyun|dashscope)", re.I)),
    ("xAI", re.compile(r"(?:\bxai\b|\bx\.ai\b|grok)", re.I)),
    ("MiniMax", re.compile(r"(?:minimax|稀宇|海螺|hailuo|\babab(?:[-_.\s]?\d|\b))", re.I)),
    ("Xiaomi", re.compile(r"(?:xiaomi|\bmimo(?:[-_.\s]?\d|\b)|小米)", re.I)),
    ("Mistral", re.compile(r"(?:mistral|mixtral|codestral|pixtral|ministral)", re.I)),
    ("Meta", re.compile(r"(?:meta[-_.\s]?llama|\bmeta\b|\bllama(?:[-_.\s]?\d|\b))", re.I)),
    ("Cohere", re.compile(r"(?:cohere|command[-_.\s]?r)", re.I)),
)


def _match_builtin_family_pattern(s: str) -> tuple[Optional[str], bool]:
    """Match a token against built-in canonical names and alias patterns.
    Returns (builtin_canon, is_exact) where is_exact=True on canonical or fullmatch hit."""
    canon = _BUILTIN_FAMILY_CASEFOLD.get(s.casefold())
    if canon is not None:
        return canon, True
    for canon, pat in _FAMILY_ALIAS_PATTERNS:
        if pat.fullmatch(s):
            return canon, True
    for canon, pat in _FAMILY_ALIAS_PATTERNS:
        if pat.search(s):
            return canon, False
    return None, False


def _validate_custom_family_key(raw: object) -> tuple[Optional[str], str]:
    if not isinstance(raw, str):
        return None, "家族名须为字符串"
    s = raw.strip()
    if not s:
        return None, "家族名不能为空"
    if PLACEHOLDER_RE.search(s):
        return None, "家族名不能为占位符"
    low = s.lower()
    if low in _EMPTY_FAMILY_TOKENS or low in _UNKNOWN_FAMILY_TOKENS:
        return None, f"禁止使用空/未知保留词 {s!r}"
    if _FAMILY_FORBIDDEN_CHARS_RE.search(s):
        return None, "家族名不能包含切分符、括号、引号或换行"
    if s[0] in _FAMILY_STRIP_CHARS or s[-1] in _FAMILY_STRIP_CHARS:
        return None, "家族名首尾不能包含会被归一化剥离的标点符号"
    if s.casefold() in _BUILTIN_FAMILY_CASEFOLD:
        return _BUILTIN_FAMILY_CASEFOLD[s.casefold()], ""
    builtin_canon, is_exact = _match_builtin_family_pattern(s)
    if builtin_canon is not None:
        if is_exact:
            return builtin_canon, f"键 {s!r} 命中内置家族别名，已规范化为内置家族 {builtin_canon!r}"
        return (
            None,
            f"家族名 {s!r} 包含内置家族 {builtin_canon!r} 的别名关键词，会被内置规则抢占；请改用不含内置关键词的名称或直接以 {builtin_canon!r} 为键追加别名",
        )
    return s, ""


def _validate_custom_family_alias(
    raw: object,
    *,
    target_canon: Optional[str] = None,
) -> tuple[Optional[str], str]:
    if not isinstance(raw, str):
        return None, "别名须为字符串"
    s = raw.strip()
    if not s:
        return None, "别名不能为空"
    if PLACEHOLDER_RE.search(s):
        return None, "别名不能为占位符"
    low = s.lower()
    if low in _EMPTY_FAMILY_TOKENS or low in _UNKNOWN_FAMILY_TOKENS:
        return None, f"禁止使用空/未知保留词 {s!r}"
    if _FAMILY_FORBIDDEN_CHARS_RE.search(s):
        return None, "别名不能包含切分符、括号、引号或换行"
    if s[0] in _FAMILY_STRIP_CHARS or s[-1] in _FAMILY_STRIP_CHARS:
        return None, "别名首尾不能包含会被归一化剥离的标点符号"
    if target_canon:
        builtin_canon, _ = _match_builtin_family_pattern(s)
        if builtin_canon is not None and builtin_canon != target_canon:
            return (
                None,
                f"别名 {s!r} 命中内置家族 {builtin_canon!r}，与目标家族 {target_canon!r} 冲突并会被内置规则抢占",
            )
    return s, ""


def _custom_token_pattern(tok: str) -> str:
    esc = re.escape(tok)
    ch0, ch1 = tok[0], tok[-1]
    left = r"(?<![A-Za-z0-9_])" if (ch0.isascii() and (ch0.isalnum() or ch0 == "_")) else ""
    right = r"(?![A-Za-z0-9_])" if (ch1.isascii() and (ch1.isalnum() or ch1 == "_")) else ""
    return f"{left}{esc}{right}"
_FAMILY_SPLIT_RE = re.compile(r"[+＋、,，/;；&|｜]+")
_ROLE_FIELD_STOP_RE = re.compile(
    r"(?:\s*[；;）)\n]"
    r"|\s*[|｜]\s*(?=(?:工具|模型|家族|模型家族|开工|交回|日期|结论|报告|产物|结果|一句话结果|偏离|说明|成员快照|子代理快照|Swarm\s*快照|20\d{2}[-/.年]))"
    r"|\s*/\s*(?=(?:工具|模型|家族|模型家族|开工|交回|日期|结论|报告|产物|结果|一句话结果|偏离|说明|成员快照|子代理快照|Swarm\s*快照)))",
    re.I,
)
_SNAPSHOT_FIELD_RE = re.compile(
    r"(?:成员快照|子代理快照|Swarm\s*快照)\s*[:：]?\s*"
    r"(?:【([^【】]*)】|\[([^\[\]]*)\]|`([^`\n]*)`|([^|｜；;，,\n）)\s]+))",
    re.I,
)
_SNAPSHOT_KEY_PRESENT_RE = re.compile(r"(?:成员快照|子代理快照|Swarm\s*快照)\s*(?:[:：【\[]|$)", re.I)


@dataclass
class MemberSnapshotResult:
    has_snapshot: bool
    snapshot_path: str
    resolved_path: Optional[Path]
    evidence_fams: set[str]
    member_records: tuple[tuple[str, str, str], ...]  # (name, model, canonical_family)
    errors: tuple[str, ...]


@dataclass(frozen=True)
class CardHeaderInfo:
    card_id: str
    task_name: str
    depends: str
    artifact_type: str
    audience: str
    has_new_header: bool
    has_h1: bool = False
    has_dep_line: bool = False
    has_type_line: bool = False
    h1_task_name: str = ""
    h1_card_id: str = ""
    cid_mismatch: bool = False
    review_requirement: str = ""
    duplicate_fields: tuple[str, ...] = ()
    execution_target: str = ""


VALID_REVIEW_REQUIREMENTS: frozenset[str] = frozenset({"跨家族", "独立", "可选"})
VALID_EXECUTION_TARGETS: frozenset[str] = frozenset({"本地", "云端沙箱", "双端"})

_EXEC_TARGET_ALIASES: dict[str, str] = {
    "本地": "本地",
    "本机": "本地",
    "仅本地": "本地",
    "本地环境": "本地",
    "local": "本地",
    "云端沙箱": "云端沙箱",
    "云端": "云端沙箱",
    "网页版": "云端沙箱",
    "网页任务模式": "云端沙箱",
    "网页版任务模式": "云端沙箱",
    "任务模式": "云端沙箱",
    "cloud": "云端沙箱",
    "双端": "双端",
    "双端皆可": "双端",
    "双端通用": "双端",
    "本地或云端": "双端",
    "不限": "双端",
    "both": "双端",
    "any": "双端",
}


_REVIEW_REQ_ALIASES: dict[str, str] = {
    "跨家族": "跨家族",
    "跨模型家族": "跨家族",
    "异家族": "跨家族",
    "不同模型家族": "跨家族",
    "跨家族复核": "跨家族",
    "跨家族独立复核": "跨家族",
    "跨模型家族复核": "跨家族",
    "跨模型家族独立复核": "跨家族",
    "独立": "独立",
    "独立复核": "独立",
    "可选": "可选",
    "无需": "可选",
    "无须": "可选",
    "无需复核": "可选",
    "无须复核": "可选",
    "免": "可选",
    "无": "可选",
}


def _strip_asterisk_emphasis(s: str) -> str:
    """Resolve CommonMark '*' delimiter runs (including nested/overlapping *** and **) to plain visible text."""
    if "*" not in s:
        return s
    n = len(s)
    runs: list[list[object]] = []  # [start, orig_len, rem_len, can_open, can_close]
    i = 0
    while i < n:
        if s[i] == "*":
            j = i
            while j < n and s[j] == "*":
                j += 1
            before = s[i - 1] if i > 0 else " "
            after = s[j] if j < n else " "
            b_ws = before.isspace()
            a_ws = after.isspace()
            b_punct = (not b_ws) and (not before.isalnum())
            a_punct = (not a_ws) and (not after.isalnum())
            left_flank = (not a_ws) and ((not a_punct) or b_ws or b_punct)
            right_flank = (not b_ws) and ((not b_punct) or a_ws or a_punct)
            runs.append([i, j - i, j - i, left_flank, right_flank])
            i = j
        else:
            i += 1
    if len(runs) < 2:
        return s

    remove_mask = [False] * n
    # CommonMark delimiter matching: scan closers left-to-right, find nearest valid opener right-to-left
    open_stack: list[int] = []
    for idx, run in enumerate(runs):
        can_close = bool(run[4])
        if can_close:
            while int(run[2]) > 0:
                matched_pos = -1
                for k in range(len(open_stack) - 1, -1, -1):
                    op = runs[open_stack[k]]
                    if int(op[2]) <= 0:
                        continue
                    # Rule of 3 when either delimiter can both open and close
                    if (bool(op[3]) and bool(op[4])) or (bool(run[3]) and bool(run[4])):
                        tot = int(op[1]) + int(run[1])
                        if tot % 3 == 0 and (int(op[1]) % 3 != 0 or int(run[1]) % 3 != 0):
                            continue
                    matched_pos = k
                    break
                if matched_pos == -1:
                    break
                op_idx = open_stack[matched_pos]
                op = runs[op_idx]
                use = 2 if (int(op[2]) >= 2 and int(run[2]) >= 2) else 1
                # Remove innermost characters of opener (right end) and closer (left end)
                op_end = int(op[0]) + int(op[2])
                for p in range(op_end - use, op_end):
                    remove_mask[p] = True
                cl_start = int(run[0]) + (int(run[1]) - int(run[2]))
                for p in range(cl_start, cl_start + use):
                    remove_mask[p] = True
                op[2] = int(op[2]) - use
                run[2] = int(run[2]) - use
                # Discard any intervening openers between matched opener and this closer
                del open_stack[matched_pos + 1 :]
                if int(op[2]) == 0:
                    del open_stack[matched_pos]
        if bool(run[3]) and int(run[2]) > 0:
            open_stack.append(idx)
    return "".join(ch for idx, ch in enumerate(s) if not remove_mask[idx])


def _strip_underscore_emphasis(s: str) -> str:
    """Resolve CommonMark '_' / '__' emphasis while strictly preserving intraword underscores (including CJK like 头_条_数字)."""
    if "_" not in s:
        return s
    for _ in range(4):
        prev = s
        # Match __...__ then _..._ only when outer boundaries are NOT alphanumeric (Unicode-aware: CJK + ASCII)
        out: list[str] = []
        i = 0
        n = len(s)
        while i < n:
            if s[i] == "_":
                j = i
                while j < n and s[j] == "_":
                    j += 1
                run_len = j - i
                before = s[i - 1] if i > 0 else " "
                if run_len in (1, 2) and not before.isalnum():
                    delim = "_" * run_len
                    # Search for matching closing delim not followed by alnum
                    pos = j
                    found = -1
                    while pos < n:
                        k = s.find(delim, pos)
                        if k == -1:
                            break
                        end_k = k + run_len
                        # Ensure exact run length (not part of longer ___ run) and not intraword on right
                        left_ok = (k == j) or (s[k - 1] != "_")
                        right_ok = (end_k == n) or (s[end_k] != "_" and not s[end_k].isalnum())
                        if left_ok and right_ok and k > j and "\n" not in s[j:k]:
                            found = k
                            break
                        pos = k + 1
                    if found != -1:
                        out.append(s[j:found])
                        i = found + run_len
                        continue
                out.append(s[i:j])
                i = j
            else:
                out.append(s[i])
                i += 1
        s = "".join(out)
        if s == prev:
            break
    return s


def _render_header_visible_text(line: str) -> str:
    """Render Markdown inline code spans, links, simple HTML tags, entities, and CommonMark emphasis (**/*/__/_)
    to plain visible text for controlled header & role-family parsing, preserving literal punctuation inside code spans."""
    _SHIELD = {
        "*": "\ue001",
        "_": "\ue002",
        "<": "\ue003",
        "&": "\ue004",
        "[": "\ue005",
        "]": "\ue006",
    }
    # Strip HTML comments with zero width (CommonMark/HTML rendering) BEFORE inline parsing
    cleaned = re.sub(r"<!--.*?-->", "", line, flags=re.S)
    parts: list[str] = []
    for sp in parse_inlines(cleaned):
        if sp.kind == "comment":
            continue
        if sp.kind == "code":
            c = sp.content
            for ch, tok in _SHIELD.items():
                c = c.replace(ch, tok)
            parts.append(c)
        else:
            t = sp.raw
            # Unwrap inline Markdown links [label](dest) -> label (non-code text only)
            t = re.sub(r"\[([^\]\r\n]+)\]\([^)\r\n]*\)", r"\1", t)
            # Strip simple inline HTML tags (e.g. <u>, </u>, <b>, <span>)
            t = re.sub(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s+[^<>\r\n]*)?/?>", "", t)
            # Decode HTML character entities (e.g. &#22411; -> 型)
            if "&" in t:
                t = html.unescape(t)
            parts.append(t)
    s = "".join(parts)
    s = _strip_asterisk_emphasis(s)
    # Also unwrap common Chinese bold-colon labels like `**产物类型：**头条数字` (punct before CJK alnum)
    s = re.sub(r"\*\*([^*\r\n]+?[:：])\*\*", r"\1", s)
    s = _strip_underscore_emphasis(s)
    for ch, tok in _SHIELD.items():
        s = s.replace(tok, ch)
    return s


def _clean_review_requirement(raw: str) -> str:
    s = _clean_header_choice(raw)
    if not s:
        return ""
    compact = re.sub(r"[\s\u3000]+", "", s)
    return _REVIEW_REQ_ALIASES.get(compact, s)


def _clean_execution_target(raw: str) -> str:
    s = _clean_header_choice(raw)
    if not s:
        return ""
    compact = re.sub(r"[\s\u3000]+", "", s)
    return _EXEC_TARGET_ALIASES.get(compact.casefold(), _EXEC_TARGET_ALIASES.get(compact, s))


def _clean_header_choice(raw: str) -> str:
    s = strip_placeholder_spans(raw).strip()
    # Multi-option template placeholders like 【格式整理｜数据与出图｜分析建模｜头条数字】 are unselected
    if "｜" in s or "|" in s or PLACEHOLDER_RE.search(raw):
        return ""
    s = s.strip(" \t\u3000【】[]<>（）()\"'“”‘’:：;；,，。")
    if not s or "｜" in s or "|" in s:
        return ""
    if s in ("分析/建模", "分析／建模"):
        return "分析建模"
    return s


_H1_CARD_ID_TOKEN = _CARD_ID_TOKEN
_H1_CARD_HEAD_RE = re.compile(
    rf"^(?:[*`]*[【\[（(]\s*[*`]*(?P<b_cid>{_H1_CARD_ID_TOKEN})[*`]*\s*[】\]）)][*`]*(?:[_\s]+|\s*[:：—–\-]+\s*)?(?P<b_rest>.*)$"
    rf"|[*`]*(?P<u_cid>{_H1_CARD_ID_TOKEN})[*`]*(?:[_\s]+|\s*[:：]\s*|\s+[—–\-]+\s*|[—–\-]+(?![Tt]?\d)\s*|(?=[\u4e00-\u9fff（(【\[]|$))(?P<u_rest>.*)$)"
)


def parse_card_header(text: str, fallback_stem: str = "") -> CardHeaderInfo:
    """Parse 0.5.0/0.5.1 card header (# T<id> <name> / > 依赖：... / > 产物类型：...) with safe fallback for legacy cards."""
    doc = parse_markdown(text, strip_comments=True)
    header_blocks: list[Block] = []
    for b in doc.blocks:
        if b.kind == "heading" and b.level == 2:
            break
        header_blocks.append(b)

    stem_valid_cid = extract_valid_card_id(fallback_stem) if fallback_stem else ""
    stem_name = fallback_stem.split("_", 1)[1].strip() if "_" in fallback_stem else fallback_stem.strip()

    h1_block = next((b for b in header_blocks if b.kind == "heading" and b.level == 1), None)
    h1_task_name = ""
    h1_cid = ""
    cid_mismatch = False
    if h1_block is not None:
        h1 = h1_block.title.strip()
        m_h1 = _H1_CARD_HEAD_RE.match(h1)
        h1_cid = ((m_h1.group("b_cid") or m_h1.group("u_cid")).strip()) if m_h1 else ""
        if m_h1 and h1_cid:
            raw_name = (m_h1.group("b_rest") if m_h1.group("b_cid") else m_h1.group("u_rest")).strip()
            h1_task_name = raw_name
            if stem_valid_cid and h1_cid.casefold() != stem_valid_cid.casefold():
                card_id = stem_valid_cid
                cid_mismatch = True
            elif not stem_valid_cid and fallback_stem.strip():
                card_id = h1_cid
                cid_mismatch = True
            else:
                card_id = stem_valid_cid or h1_cid
            base_task_name = raw_name if raw_name else (stem_name or card_id)
        else:
            card_id = stem_valid_cid
            h1_task_name = h1
            base_task_name = h1 or stem_name or card_id
    else:
        card_id = stem_valid_cid
        base_task_name = stem_name or card_id

    depends = "—"
    explicit_task_name = ""
    artifact_type = ""
    audience = ""
    review_requirement = ""
    execution_target = ""
    has_dep_line = False
    has_type_line = False
    art_occurrences = 0
    rev_occurrences = 0
    exec_tgt_occurrences = 0
    _HDR_NEXT_FIELD = r"(?:[\s\u3000；;，,]+|\s*[|｜]\s*)?(?:任务名|依赖|产物类型|复核要求|成品给谁看|运行载体)\s*[:：]"

    for b in header_blocks:
        if b.kind not in ("paragraph", "list_item"):
            continue
        for ln in b.lines:
            s = re.sub(r"^(?:>\s*)+", "", ln).strip()
            if not s:
                continue
            s = _render_header_visible_text(s).strip()
            if not s:
                continue
            m_dep = re.search(r"(?:^|[\s\u3000；;|｜,，])依赖\s*[:：]\s*(.*)$", s)
            if m_dep and not has_dep_line:
                dep_raw = re.split(
                    r"(?:[\s\u3000；;]+|\s*[|｜]\s*)(?=(?:任务名|产物类型|复核要求|成品给谁看|运行载体)\s*[:：])",
                    m_dep.group(1),
                )[0]
                is_tpl_dep = bool(
                    PLACEHOLDER_RE.search(dep_raw)
                    or ("【" in dep_raw and "】" in dep_raw and ("分隔" in dep_raw or "卡号" in dep_raw))
                )
                if not is_tpl_dep:
                    has_dep_line = True
                    dep_clean = strip_placeholder_spans(dep_raw).strip(" \t\u3000；;。")
                    depends = dep_clean if dep_clean else "—"
            m_tname = re.search(
                r"(?:^|[\s\u3000；;|｜,，])任务名\s*[:：]\s*(.*?)(?=(?:[\s\u3000；;]+|\s*[|｜]\s*)(?:依赖|产物类型|复核要求|成品给谁看|运行载体)\s*[:：]|$)",
                s,
            )
            if m_tname and not explicit_task_name:
                tname_raw = m_tname.group(1).strip(" \t\u3000")
                if tname_raw and not PLACEHOLDER_RE.search(tname_raw) and not (tname_raw.startswith("【") and tname_raw.endswith("】")):
                    explicit_task_name = tname_raw
            for m_art in re.finditer(
                rf"(?:^|[\s\u3000；;|｜,，])产物类型\s*[:：]\s*(.*?)(?={_HDR_NEXT_FIELD}|$)",
                s,
            ):
                art_occurrences += 1
                if not has_type_line:
                    has_type_line = True
                    artifact_type = _clean_header_choice(m_art.group(1))
            for m_rev in re.finditer(
                rf"(?:^|[\s\u3000；;|｜,，])复核要求\s*[:：]\s*(.*?)(?={_HDR_NEXT_FIELD}|$)",
                s,
            ):
                rev_occurrences += 1
                if not review_requirement:
                    review_requirement = _clean_review_requirement(m_rev.group(1))
            for m_et in re.finditer(
                rf"(?:^|[\s\u3000；;|｜,，])运行载体\s*[:：]\s*(.*?)(?={_HDR_NEXT_FIELD}|$)",
                s,
            ):
                exec_tgt_occurrences += 1
                if not execution_target:
                    execution_target = _clean_execution_target(m_et.group(1))
            m_aud = re.search(
                rf"(?:^|[\s\u3000；;|｜,，])成品给谁看\s*[:：]\s*(.*?)(?={_HDR_NEXT_FIELD}|$)",
                s,
            )
            if m_aud and not audience:
                audience = _clean_header_choice(m_aud.group(1))

    dup_fields: list[str] = []
    if art_occurrences > 1:
        dup_fields.append("产物类型")
    if rev_occurrences > 1:
        dup_fields.append("复核要求")
    if exec_tgt_occurrences > 1:
        dup_fields.append("运行载体")

    final_task_name = explicit_task_name or base_task_name
    return CardHeaderInfo(
        card_id=card_id,
        task_name=final_task_name,
        depends=depends,
        artifact_type=artifact_type,
        audience=audience,
        has_new_header=bool((h1_block is not None or explicit_task_name) and has_dep_line),
        has_h1=(h1_block is not None),
        has_dep_line=has_dep_line,
        has_type_line=has_type_line,
        h1_task_name=h1_task_name,
        h1_card_id=h1_cid,
        cid_mismatch=cid_mismatch,
        review_requirement=review_requirement,
        duplicate_fields=tuple(dup_fields),
        execution_target=execution_target,
    )


def parse_card_state_label(text: str) -> tuple[Optional[str], str]:
    """Return (state_emoji, '符号+紧跟的状态词') from top-level 状态 line inside 进度回写."""
    doc = parse_markdown(text, strip_comments=True)
    for b in extract_progress_blocks(doc):
        if b.kind == "list_item":
            if b.indent != 0:
                continue
            candidates = [(b.visible_lines(include_code=False)[0], b.visible_lines(include_code=True)[0])]
        elif b.kind == "paragraph":
            candidates = list(zip(b.visible_lines(include_code=False), b.visible_lines(include_code=True)))
        else:
            continue

        for non_code_ln, with_code_ln in candidates:
            if not non_code_ln or non_code_ln[0] in (" ", "\t", ">"):
                continue
            m = CARD_STATE_LINE_RE.match(non_code_ln)
            if not m:
                continue
            src_val = m.group(1)
            mark = STATE_RE.search(src_val)
            if not mark:
                m_full = CARD_STATE_LINE_RE.match(with_code_ln)
                if m_full:
                    src_val = m_full.group(1)
                    mark = STATE_RE.search(src_val)
            if not mark:
                return None, ""
            sym = mark.group(0)
            disp_sym = "🗄️" if sym == "🗄" else ("⏸️" if sym == "⏸" else sym)
            tail = src_val[mark.end() :].lstrip("\ufe0f \t*")
            m_word = re.match(r"^([^\s（(【\[<；;，,。/|`*—–\-]+)", tail)
            cand_word = m_word.group(1) if m_word else ""
            if not cand_word or re.match(r"^\d", cand_word):
                word = _DEFAULT_STATE_WORDS.get(sym, "")
            else:
                word = cand_word
            return sym, f"{disp_sym}{word}"
    return None, ""


def parse_card_state_note(text: str) -> str:
    """Return trailing parenthetical note '（...）' / '(...)' on top-level 状态 line inside 进度回写, or ''."""
    doc = parse_markdown(text, strip_comments=True)
    for b in extract_progress_blocks(doc):
        if b.kind == "list_item":
            if b.indent != 0:
                continue
            candidates = [(b.visible_lines(include_code=False)[0], b.visible_lines(include_code=True)[0])]
        elif b.kind == "paragraph":
            candidates = list(zip(b.visible_lines(include_code=False), b.visible_lines(include_code=True)))
        else:
            continue

        for non_code_ln, with_code_ln in candidates:
            if not non_code_ln or non_code_ln[0] in (" ", "\t", ">"):
                continue
            m = CARD_STATE_LINE_RE.match(non_code_ln)
            if not m:
                continue
            src_val = m.group(1)
            mark = STATE_RE.search(src_val)
            m_full = CARD_STATE_LINE_RE.match(with_code_ln)
            if m_full:
                full_val = m_full.group(1)
                full_mark = STATE_RE.search(full_val)
                if full_mark:
                    src_val = full_val
                    mark = full_mark
            if not mark:
                return ""
            sym = mark.group(0)
            tail = src_val[mark.end() :].lstrip("\ufe0f \t*")
            m_word = re.match(r"^([^\s（(【\[<；;，,。/|`*—–\-]+)", tail)
            cand_word = m_word.group(1) if m_word else ""
            if not cand_word or re.match(r"^\d", cand_word):
                rem = tail.strip(" \t*")
            else:
                rem = tail[m_word.end() :].strip(" \t*")
            if rem and (rem[0] not in ("（", "(") or rem[-1] not in ("）", ")")):
                m_p = re.search(r"([（(].*[）)])$", rem)
                rem = m_p.group(1).strip() if m_p else ""
            if not rem or rem[0] not in ("（", "(") or rem[-1] not in ("）", ")"):
                return ""
            if PLACEHOLDER_RE.search(rem):
                return ""
            if rem in ("（不可派）", "(不可派)") and sym == "🟠":
                return ""
            return rem
    return ""


_EXECUTOR_LINE_RE = re.compile(r"^(?:[-*+][ \t]+)?\*{0,2}执行方\*{0,2}[ \t]*[:：](.*)$")
_REVIEWER_LINE_RE = re.compile(
    rf"^(?:[-*+][ \t]+)?\*{{0,2}}{_REVIEWER_PREFIX_RE_SRC}?\*{{0,2}}复核方\*{{0,2}}"
    r"(?:[ \t]*(?:（[^（）\n]{1,24}）|\([^()\n]{1,24}\)|【[^【】\n]{1,24}】|\[[^\[\]\n]{1,24}\]|[RrvV]?\d{1,2}))?"
    r"\*{0,2}[ \t]*[:：](.*)$"
)


def _extract_progress_role_entries(text: str, role: str) -> list[tuple[str, str]]:
    """Return [(row_label, stripped_rest), ...] for every top-level '执行方：' or '复核方[标签]：' inside 进度回写."""
    line_re = _EXECUTOR_LINE_RE if role == "executor" else _REVIEWER_LINE_RE
    doc = parse_markdown(text, strip_comments=True)
    entries: list[tuple[str, str]] = []
    for b in extract_progress_blocks(doc):
        if b.kind == "list_item" and b.indent == 0:
            triples = [(b.start_line, b.lines[0], b.line_inlines[0])]
        elif b.kind == "paragraph":
            triples = [
                (b.start_line + offset, raw_ln, spans)
                for offset, (raw_ln, spans) in enumerate(zip(b.lines, b.line_inlines))
                if raw_ln and raw_ln[0] not in (" ", "\t", ">")
            ]
        else:
            continue
        for line_idx, _, spans in triples:
            if role == "reviewer":
                ln = _line_visible_excluding_unclosed_comment(doc, line_idx, spans).strip()
            else:
                ln = "".join(sp.raw for sp in spans if sp.kind != "comment").strip()
            if not ln or ln.startswith(">"):
                continue
            m = line_re.match(ln)
            if m:
                rest = m.group(1).strip()
                head = re.split(r"[:：]", ln, maxsplit=1)[0]
                head = re.sub(r"^[-*+][ \t]+", "", head).replace("*", "").strip()
                label = head or ("执行方" if role == "executor" else "复核方")
                entries.append((label, rest))
    return entries


def _extract_progress_role_rests(text: str, role: str) -> list[str]:
    """Return stripped text after every top-level '执行方：' or '复核方[标签]：' inside 进度回写."""
    return [rest for _, rest in _extract_progress_role_entries(text, role)]


def _extract_progress_role_rest(text: str, role: str) -> str:
    """Return stripped text after first '执行方：' or '复核方：' inside 进度回写, or '' if absent."""
    rests = _extract_progress_role_rests(text, role)
    return rests[0] if rests else ""


def normalize_family_name(
    raw: str,
    custom_families: Optional[Mapping[str, Sequence[str]]] = None,
) -> str:
    """Normalize a family/model token to canonical family name, 'UNKNOWN' if unrecognized, or '' if blank/placeholder."""
    if not raw or PLACEHOLDER_RE.search(raw):
        return ""
    s = strip_placeholder_spans(raw).strip(_FAMILY_STRIP_CHARS)
    if not s:
        return ""
    low = s.lower()
    if low in _UNKNOWN_FAMILY_TOKENS:
        return "UNKNOWN"
    if low in _BLANK_ONLY_FAMILY_TOKENS:
        return ""
    for canon, pat in _FAMILY_ALIAS_PATTERNS:
        if pat.search(s):
            return canon
    if custom_families and isinstance(custom_families, Mapping):
        entries: list[tuple[str, int, str]] = []
        for raw_canon, raw_aliases in custom_families.items():
            canon, _ = _validate_custom_family_key(raw_canon)
            if canon is None:
                continue
            if not isinstance(raw_aliases, Sequence) or isinstance(raw_aliases, (str, bytes)):
                continue
            valid_aliases: list[str] = []
            for raw_a in raw_aliases:
                clean_a, _ = _validate_custom_family_alias(raw_a, target_canon=canon)
                if clean_a is not None:
                    valid_aliases.append(clean_a)
            if not valid_aliases:
                continue
            entries.append((canon, 0, canon))
            for a in valid_aliases:
                entries.append((a, 1, canon))
        if entries:
            s_cf = s.casefold()
            for tok, _, canon in sorted(entries, key=lambda e: e[1]):
                if s_cf == tok.casefold():
                    return canon
            for tok, _, canon in sorted(entries, key=lambda e: (-len(e[0]), e[1])):
                if re.search(_custom_token_pattern(tok), s, re.I):
                    return canon
    return "UNKNOWN"


def _extract_role_family_raw_slot(role_rest: str) -> str:
    """Extract raw family slot text from a progress row (supports 家族：【...】, 家族：..., ｜【...】｜, and Tool/Model/Family)."""
    if not role_rest:
        return ""

    norm_rest = _render_header_visible_text(role_rest)

    # 1. Explicit 家族 / 模型家族 tag (prefer the last non-empty explicit tag for multi-round rows)
    explicit_pat = re.compile(
        r"(?:模型家族|家族)\s*(?:"
        r"[:：]?\s*【(?P<cn_brk>[^【】]*)】"
        r"|[:：]?\s*\[(?P<sq_brk>[^\[\]]*)\]"
        r"|[:：]?\s*[（(](?P<par_brk>[^（）()]*)[）)]"
        r"|[:：]\s*(?P<kv>[^\n]+)"
        r"|\s+(?P<sp>[^\s|｜；;）)/]+)"
        r")"
    )
    matches = list(explicit_pat.finditer(norm_rest))
    if matches:
        last_val = ""
        for m in matches:
            cand = ""
            for grp in ("cn_brk", "sq_brk", "par_brk", "sp"):
                val = m.group(grp)
                if val is not None:
                    cand = val.strip()
                    break
            else:
                kv = m.group("kv") or ""
                cand = _ROLE_FIELD_STOP_RE.split(kv, maxsplit=1)[0].strip()
            if cand and cand.lower() not in _BLANK_ONLY_FAMILY_TOKENS:
                last_val = cand
        return last_val

    # 2. Legacy pipe-delimited row with bracketed family token, e.g. '（Tool｜Model｜【Google】｜2026-12-04）'
    no_code = re.sub(r"`[^`]*`", " ", role_rest)
    if "｜" in no_code or "|" in no_code:
        for seg in re.split(r"[|｜]", no_code):
            m_b = re.fullmatch(r"\s*【([^【】]+)】\s*", seg)
            if m_b:
                cand = m_b.group(1).strip()
                if cand and not re.search(r"20\d{2}[-/.年]", cand):
                    return cand

    # 3. Legacy slash-separated 'Tool / Model / Family' (including r1/r2 '【Tool/Model/Family，date】')
    if not any(k in role_rest for k in ("工具", "模型", "家族")):
        brk_segs = re.findall(r"【([^【】]+)】", no_code)
        for seg in reversed(brk_segs):
            if seg.count("/") >= 2:
                parts = [p.strip() for p in seg.split("/")]
                if len(parts) >= 3 and parts[2]:
                    return re.split(r"[，,；;｜|]", parts[2], maxsplit=1)[0].strip()
        head_clause = re.split(r"[；;]", no_code)[0]
        parts = [p.strip() for p in head_clause.split("/")]
        if len(parts) >= 3 and parts[2]:
            return re.split(r"[，,；;｜|]", parts[2], maxsplit=1)[0].strip()
    return ""


def extract_card_role_family(text: str, role: str) -> str:
    """Extract cleaned model family from 执行方 ('executor') or 复核方 ('reviewer') line in 进度回写.
    Returns '' if missing/empty, or 'UNKNOWN' if explicitly UNKNOWN. Retained for backward compatibility."""
    role_rest = _extract_progress_role_rest(text, role)
    if not role_rest:
        return ""
    raw = _extract_role_family_raw_slot(role_rest)
    if not raw or PLACEHOLDER_RE.search(raw):
        return ""
    s = strip_placeholder_spans(raw).strip(_FAMILY_STRIP_CHARS)
    if not s:
        return ""
    if s.lower() == "unknown":
        return "UNKNOWN"
    if s.lower() in _EMPTY_FAMILY_TOKENS:
        return ""
    return s


def _extract_single_row_families(
    role_rest: str,
    custom_families: Optional[Mapping[str, Sequence[str]]] = None,
) -> set[str]:
    fams: set[str] = set()
    raw = _extract_role_family_raw_slot(role_rest)
    if not raw or PLACEHOLDER_RE.search(raw):
        return fams
    cleaned = strip_placeholder_spans(raw).strip()
    if not cleaned:
        return fams
    for tok in _FAMILY_SPLIT_RE.split(cleaned):
        tok_s = tok.strip()
        if not tok_s:
            continue
        norm = normalize_family_name(tok_s, custom_families=custom_families)
        if norm:
            fams.add(norm)
    return fams


def extract_card_role_families(
    text: str,
    role: str,
    custom_families: Optional[Mapping[str, Sequence[str]]] = None,
) -> set[str]:
    """Extract canonical model family set from 执行方 ('executor') or 复核方 ('reviewer') line(s) in 进度回写.
    Aggregates the union across all matching role rows; splits multi-family strings on [+＋、,，/;&|｜]."""
    rests = _extract_progress_role_rests(text, role)
    if not rests:
        return set()
    fams: set[str] = set()
    for role_rest in rests:
        fams |= _extract_single_row_families(role_rest, custom_families=custom_families)
    return fams


def find_incomplete_reviewer_rows(
    text: str,
    custom_families: Optional[Mapping[str, Sequence[str]]] = None,
) -> list[str]:
    """Return labels of non-placeholder reviewer rows whose extracted family set is empty."""
    incomplete: list[str] = []
    for row_label, rest in _extract_progress_role_entries(text, "reviewer"):
        if not _extract_single_row_families(rest, custom_families=custom_families):
            _, is_ph, _ = _check_single_role_rest(rest, row_label)
            if not is_ph:
                incomplete.append(row_label)
    return incomplete


def parse_member_snapshot_families(
    card_text: str,
    project_root: Path,
    custom_families: Optional[Mapping[str, Sequence[str]]] = None,
) -> MemberSnapshotResult:
    """Parse optional member-model snapshot JSON referenced in 执行方 line ('成员快照：<path>').
    Supports backward-compatible aliases ('子代理快照' / 'Swarm快照'). Returns has_snapshot=False when absent."""
    role_rest = _extract_progress_role_rest(card_text, "executor")
    if not role_rest or not _SNAPSHOT_KEY_PRESENT_RE.search(role_rest):
        return MemberSnapshotResult(
            has_snapshot=False,
            snapshot_path="",
            resolved_path=None,
            evidence_fams=set(),
            member_records=(),
            errors=(),
        )

    m = _SNAPSHOT_FIELD_RE.search(role_rest)
    raw_path = ""
    if m is not None:
        raw_path = next((g.strip() for g in m.groups() if g is not None), "").strip()
    raw_path = raw_path.strip("`'\" \t")

    if raw_path.lower() in ("无", "none", "-", "—", "--", "n/a"):
        return MemberSnapshotResult(
            has_snapshot=False,
            snapshot_path="",
            resolved_path=None,
            evidence_fams=set(),
            member_records=(),
            errors=(),
        )

    if not raw_path or PLACEHOLDER_RE.search(raw_path):
        return MemberSnapshotResult(
            has_snapshot=True,
            snapshot_path=raw_path,
            resolved_path=None,
            evidence_fams=set(),
            member_records=(),
            errors=("成员快照路径为空或未填",),
        )

    p = Path(raw_path)
    resolved = p if p.is_absolute() else (Path(project_root) / p)
    if not resolved.is_file():
        return MemberSnapshotResult(
            has_snapshot=True,
            snapshot_path=raw_path,
            resolved_path=resolved,
            evidence_fams=set(),
            member_records=(),
            errors=(f"成员快照文件不存在：{raw_path}",),
        )

    try:
        data = json.loads(resolved.read_bytes().decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return MemberSnapshotResult(
            has_snapshot=True,
            snapshot_path=raw_path,
            resolved_path=resolved,
            evidence_fams=set(),
            member_records=(),
            errors=(f"成员快照 JSON 读取失败（{raw_path}）：{exc}",),
        )

    if not isinstance(data, dict):
        return MemberSnapshotResult(
            has_snapshot=True,
            snapshot_path=raw_path,
            resolved_path=resolved,
            evidence_fams=set(),
            member_records=(),
            errors=(f"成员快照顶层须为 JSON 对象：{raw_path}",),
        )

    members = data.get("members")
    if not isinstance(members, list) or not members:
        return MemberSnapshotResult(
            has_snapshot=True,
            snapshot_path=raw_path,
            resolved_path=resolved,
            evidence_fams=set(),
            member_records=(),
            errors=(f"成员快照 members 字段缺失或为空：{raw_path}",),
        )

    evidence_fams: set[str] = set()
    records: list[tuple[str, str, str]] = []
    errors: list[str] = []

    coord_model = str(data.get("coordinator_model") or "").strip()
    coord_decl = str(data.get("coordinator_family") or "").strip()
    if coord_model or coord_decl:
        c_fam = (
            normalize_family_name(coord_model, custom_families=custom_families)
            if coord_model
            else normalize_family_name(coord_decl, custom_families=custom_families)
        )
        if not c_fam:
            c_fam = "UNKNOWN"
        evidence_fams.add(c_fam)
        records.append(("coordinator", coord_model or coord_decl, c_fam))
        if c_fam == "UNKNOWN":
            errors.append(f"成员快照 coordinator 模型无法识别为规范家族：{coord_model or coord_decl}")

    for idx, item in enumerate(members, 1):
        if not isinstance(item, dict):
            evidence_fams.add("UNKNOWN")
            errors.append(f"成员快照第 {idx} 项非 JSON 对象")
            continue
        name = str(item.get("name") or "").strip() or f"member#{idx}"
        model = str(item.get("model") or "").strip()
        decl = str(item.get("family") or "").strip()

        fam_from_model = normalize_family_name(model, custom_families=custom_families) if model else ""
        fam_from_decl = normalize_family_name(decl, custom_families=custom_families) if decl else ""

        if model:
            if not fam_from_model or fam_from_model == "UNKNOWN":
                evidence_fams.add("UNKNOWN")
                records.append((name, model, "UNKNOWN"))
                errors.append(f"成员 {name}（模型 {model}）无法识别为规范家族（UNKNOWN）")
            else:
                evidence_fams.add(fam_from_model)
                records.append((name, model, fam_from_model))
                if fam_from_decl and fam_from_decl != "UNKNOWN" and fam_from_decl != fam_from_model:
                    evidence_fams.add(fam_from_decl)
                    errors.append(
                        f"成员 {name} 模型 {model}（派生 {fam_from_model}）与声明家族 {decl}（{fam_from_decl}）不一致"
                    )
        elif decl:
            fam_use = fam_from_decl or "UNKNOWN"
            evidence_fams.add(fam_use)
            records.append((name, decl, fam_use))
            if fam_use == "UNKNOWN":
                errors.append(f"成员 {name} 声明家族 {decl} 无法识别（UNKNOWN）")
        else:
            evidence_fams.add("UNKNOWN")
            records.append((name, "", "UNKNOWN"))
            errors.append(f"成员 {name} 缺少 model 与 family 字段（UNKNOWN）")

    if not evidence_fams:
        errors.append(f"成员快照未派生出任何有效家族：{raw_path}")

    return MemberSnapshotResult(
        has_snapshot=True,
        snapshot_path=raw_path,
        resolved_path=resolved,
        evidence_fams=evidence_fams,
        member_records=tuple(records),
        errors=tuple(errors),
    )


def extract_prompt_headings(text: str) -> list[str]:
    doc = parse_markdown(text)
    return [b.title for b in doc.blocks if b.kind == "heading" and PROMPT_TITLE_RE.search(b.title)]


def prompt_section_has_fenced_code(body: str) -> bool:
    """Return True iff section body contains >=1 closed, non-empty fenced code block (``` or ~~~),
    skipping HTML comments and rejecting fences inside an unclosed `<!--` ambiguity zone."""
    sec_doc = parse_markdown(body, strip_comments=True)
    for blk in sec_doc.blocks:
        if (
            blk.kind == "fenced_code"
            and blk.is_closed
            and len(blk.lines) >= 2
            and _line_unclosed_comment_cutoff(sec_doc, blk.start_line) is None
        ):
            if "\n".join(blk.lines[1:-1]).strip():
                return True
    return False


def find_prompt_sections_without_fence(text: str) -> list[str]:
    """Return titles of prompt sections matched by extract_prompt_headings that lack a closed,
    non-empty fenced code block outside HTML comments and unclosed `<!--` ambiguity zones."""
    doc = parse_markdown(text, strip_comments=True)
    blocks = doc.blocks
    headings = [(idx, b) for idx, b in enumerate(blocks) if b.kind == "heading"]
    missing: list[str] = []
    n_blocks = len(blocks)
    for h_pos, (blk_idx, b) in enumerate(headings):
        if not PROMPT_TITLE_RE.search(b.title):
            continue
        end_blk_idx = n_blocks
        for nxt_blk_idx, nxt in headings[h_pos + 1 :]:
            if nxt.level <= b.level:
                end_blk_idx = nxt_blk_idx
                break
        has_valid_fence = False
        for blk in blocks[blk_idx + 1 : end_blk_idx]:
            if (
                blk.kind == "fenced_code"
                and blk.is_closed
                and len(blk.lines) >= 2
                and _line_unclosed_comment_cutoff(doc, blk.start_line, min_inline_line=b.start_line) is None
                and "\n".join(blk.lines[1:-1]).strip()
            ):
                has_valid_fence = True
                break
        if not has_valid_fence:
            missing.append(b.title)
    return missing


def top_card_sections(text: str, k: int = 3) -> str:
    doc = parse_markdown(text)
    h2_starts = [b.start_line for b in doc.blocks if b.kind == "heading" and b.level == 2]
    secs: list[tuple[str, list[str]]] = []
    if not h2_starts:
        secs.append(("(卡头)", list(doc.lines)))
    else:
        secs.append(("(卡头)", list(doc.lines[: h2_starts[0]])))
        for idx, s in enumerate(h2_starts):
            e = h2_starts[idx + 1] if idx + 1 < len(h2_starts) else len(doc.lines)
            title = doc.lines[s].lstrip()[2:].strip()
            secs.append((title, list(doc.lines[s:e])))
    sized: list[tuple[str, int]] = []
    for t, ls in secs:
        if not "\n".join(ls).strip():
            continue
        prefix = re.split(r"[（(]", t)[0].strip()
        label = (prefix if len(prefix) >= 6 else t)[:20].rstrip()
        sized.append((label, len("\n".join(ls).encode("utf-8"))))
    sized.sort(key=lambda x: x[1], reverse=True)
    return " / ".join(f"「{t}」{b}B" for t, b in sized[:k])


# =====================================================================
# Entrypoint 2: 分交接段 (STATUS.md Segmentation)
# =====================================================================


@dataclass(frozen=True)
class StatusDocument:
    preamble: list[str]
    blocks: list[str]
    gaps: list[str]
    postamble: list[str]


_SNAPSHOT_HEAD_RE = re.compile(r"^[\[（(【]?\s*(?:现状一屏|current\s+snapshot)\b", re.I)
_BARE_ARCHIVE_HEAD_RE = re.compile(
    r"^[\[（(【]?\s*(?:STATUS[_\s-]*|历史|旧段|更早(?:的)?)*(?:交接段?)?(?:归档|archive(?:d)?)"
    r"(?:\s*(?:说明|记录|索引|汇总|目录|备注|提示|文件|notes?|summary|index|log))?(?:\s*$|[\s:：—–\-（(\[【])",
    re.I,
)
_ARCHIVE_META_RE = re.compile(
    r"(?:归档|archive(?:d)?)\s*(?:说明|记录|索引|汇总|目录|备注|提示|notes?|summary|index)\b",
    re.I,
)


def is_handoff_heading(title: str) -> bool:
    """Recognized handoff headings: contain Handoff/交接, start with date, or start with T<id> + date.
    Headings whose subject is an archive/snapshot notice ('## 归档说明...', '## 2026-09-15 归档说明', '## 现状一屏...')
    are NOT handoff headings, whereas real handoffs mentioning '归档' in their topic ('## Handoff（2026-11-11，T5 归档整理）') ARE.
    Note: Both ## and ### are valid handoff levels; avoid using 'Handoff'/'交接' in inner ### subheadings."""
    t = title.strip()
    if not t:
        return False
    if _SNAPSHOT_HEAD_RE.match(t) or _BARE_ARCHIVE_HEAD_RE.match(t):
        return False
    has_explicit_handoff = bool(
        re.search(r"(?i)handoff|交接", t)
        or (re.match(r"^[\[（(【]?\s*T\d+[A-Za-z0-9-]*\b", t, re.I) and FLEX_DATE_TOKEN_RE.search(t))
    )
    if _ARCHIVE_META_RE.search(t) and not has_explicit_handoff:
        return False
    return bool(has_explicit_handoff or HEADING_DATE_START_RE.match(t))


def trim_blank_lines(ls: list[str]) -> str:
    s = 0
    e = len(ls)
    while s < e and not ls[s].strip():
        s += 1
    while e > s and not ls[e - 1].strip():
        e -= 1
    return "\n".join(ls[s:e])


def parse_status_document(text: str) -> StatusDocument:
    """Split STATUS.md into preamble, handoff blocks, inter-block gaps, and postamble using block AST."""
    doc = parse_markdown(text)
    lines = list(doc.lines)
    headings: list[tuple[int, int, str]] = [
        (b.start_line, b.level, b.non_code_text().strip())
        for b in doc.blocks
        if b.kind == "heading"
    ]

    handoff_heads = [
        (i, lvl, t)
        for i, lvl, t in headings
        if lvl in (2, 3) and is_handoff_heading(t) and not HANDOFF_INNER_HEAD_RE.match(t)
    ]
    if not handoff_heads:
        return StatusDocument(preamble=lines, blocks=[], gaps=[], postamble=[])

    handoff_starts = {i for i, _, _ in handoff_heads}
    first_start = handoff_heads[0][0]
    preamble = lines[:first_start]

    blocks: list[str] = []
    gaps: list[str] = []
    postamble: list[str] = []
    prev_end = first_start
    for idx, (start, cur_lvl, _) in enumerate(handoff_heads):
        gap_str = trim_blank_lines(lines[prev_end:start]) if idx > 0 else ""
        gaps.append(gap_str)
        next_end = next(
            (
                i
                for i, lvl, t in headings
                if i > start
                and (
                    i in handoff_starts
                    or lvl < cur_lvl
                    or (lvl == cur_lvl and not HANDOFF_INNER_HEAD_RE.match(t))
                )
            ),
            len(lines),
        )
        seg_lines = list(lines[start:next_end])
        if idx == len(handoff_heads) - 1:
            trailing_non_handoff = lines[next_end:]
            while seg_lines and not seg_lines[-1].strip():
                seg_lines.pop()
            footer_tmp: list[str] = []
            while seg_lines and re.match(r"^>\s*⚠️", seg_lines[-1].strip()):
                footer_tmp.append(seg_lines.pop())
                while seg_lines and not seg_lines[-1].strip():
                    seg_lines.pop()
            postamble = list(reversed(footer_tmp)) + trailing_non_handoff
        blocks.append(trim_blank_lines(seg_lines))
        prev_end = next_end

    return StatusDocument(preamble=preamble, blocks=blocks, gaps=gaps, postamble=postamble)


def parse_status(text: str) -> tuple[list[str], list[str], list[str]]:
    """Split STATUS.md into (preamble_lines, handoff_blocks, postamble_lines)."""
    sdoc = parse_status_document(text)
    return sdoc.preamble, sdoc.blocks, sdoc.postamble


def handoff_blocks(status: str) -> list[str]:
    """Return stripped handoff blocks in STATUS.md."""
    return [b.strip() for b in parse_status_document(status).blocks]


def block_latest_date(seg: str, today: date) -> Optional[date]:
    """Extract date of a single handoff block: heading first, then non-code body."""
    seg_doc = parse_markdown(seg)
    if not seg_doc.blocks:
        return None
    first = seg_doc.blocks[0]
    if first.kind == "heading":
        d = latest_date(first.non_code_text(), today)
        if d is not None:
            return d
    body_txt = non_code_blocks_text(list(seg_doc.blocks), include_inline_code=False)
    return latest_date(body_txt, today)


def handoffs_latest_date(blocks: list[str], today: date) -> Optional[date]:
    """Extract latest date across handoff blocks: per block (heading first, fallback to non-code body), then max."""
    dates = [d for seg in blocks for d in (block_latest_date(seg, today),) if d is not None]
    return max(dates) if dates else None


def status_fallback_scan(status: str, today: date) -> tuple[Optional[date], list[date], list[str], str]:
    """Scan fallback dates in STATUS.md body text only (excluding all headings, code, and comments)."""
    doc = parse_markdown(status)
    lines_buf: list[str] = []
    for b in doc.blocks:
        if b.kind in (*_NON_CONTENT_BLOCK_KINDS, "heading"):
            continue
        for ln in b.visible_lines(include_code=False):
            if re.search(r"STATUS_归档_|更早的交接段已归档", ln):
                continue
            lines_buf.append(ln)
    joined = "\n".join(lines_buf)
    valid, invalid = scan_dates(joined)
    le_today = [d for d in valid if d <= today]
    return (max(le_today) if le_today else None), valid, invalid, "STATUS 正文"


def missing_handoff_sections(seg: str) -> list[str]:
    """Return missing required 4-section labels in a single handoff segment using parsed blocks."""
    seg_doc = parse_markdown(seg)
    visible_lines: list[str] = []
    for b in seg_doc.blocks:
        if b.kind in _NON_CONTENT_BLOCK_KINDS:
            continue
        if b.kind == "heading":
            visible_lines.append(b.lines[0])
        else:
            visible_lines.extend(b.visible_lines(include_code=False))
    joined = "\n".join(visible_lines)
    return [label for label, pat in HANDOFF_SECTIONS if not any(pat.search(ln) for ln in joined.splitlines())]


# =====================================================================
# Entrypoint 3: 取 §3 日期与条目 (AGENTS.md §3 Parsing)
# =====================================================================


@dataclass(frozen=True)
class Sec3Info:
    exists: bool
    latest_date: Optional[date]
    is_placeholder: bool
    missing_msg: str
    heading_line: str
    start_line: int
    end_line: int
    lead_lines: list[str]
    entries: list[tuple[str, list[str]]]  # ('archivable' | 'trailer', raw_lines)


def extract_sec3_info(agents_text: str, today: date) -> Sec3Info:
    doc = parse_markdown(agents_text)
    rng = find_section_range(doc, "3", {"现在在哪", "Where We Are Now"})
    if rng is None:
        return Sec3Info(False, None, False, "§3 没有有效日期", "", 0, 0, [], [])
    s, e, head_blk = rng
    sec_blocks = [b for b in doc.blocks if s <= b.start_line and b.end_line <= e]

    vis_lines: list[str] = []
    for b in sec_blocks:
        if b.kind in _NON_CONTENT_BLOCK_KINDS:
            continue
        if b.kind == "heading":
            vis_lines.append(" ".join(b.visible_lines(include_code=False)))
        else:
            vis_lines.extend(b.visible_lines(include_code=False))

    has_placeholder = any(
        PLACEHOLDER_SPAN_RE.search(ln) or PLACEHOLDER_RE.search(ln) or BARE_DATE_EXAMPLE_RE.search(ln)
        for ln in vis_lines
    )
    real_text = strip_placeholder_spans("\n".join(vis_lines))
    sec3_date = latest_date(real_text, today)
    is_ph = sec3_date is None and has_placeholder
    missing_msg = "§3 还是模板占位" if is_ph else "§3 没有有效日期"

    lead_lines: list[str] = []
    entries: list[tuple[str, list[str]]] = []
    for b in sec_blocks[1:]:
        if b.kind == "list_item" and b.indent == 0 and b.bullet in ("-", "*", "+"):
            first_ln = b.lines[0]
            is_ptr = bool(re.match(r"^[-*+]\s+`?→", first_ln))
            is_blk = bool(re.match(r"^[-*+]\s+\**(?:阻塞|Blockers?)\**[:：]?", first_ln, re.I))
            kind = "trailer" if (is_ptr or is_blk) else "archivable"
            entries.append((kind, list(b.lines)))
        else:
            lead_lines.extend(b.lines)

    return Sec3Info(
        exists=True,
        latest_date=sec3_date,
        is_placeholder=is_ph,
        missing_msg=missing_msg,
        heading_line=doc.lines[s],
        start_line=s,
        end_line=e,
        lead_lines=lead_lines,
        entries=entries,
    )


# =====================================================================
# Entrypoint 4: 取 TL;DR (AGENTS.md TL;DR Parsing)
# =====================================================================


@dataclass(frozen=True)
class TldrInfo:
    exists: bool
    unfilled: bool
    latest_date: Optional[date]
    raw_text: str


_ANGLE_PLACEHOLDER_RE = re.compile(r"<[^>\s]+>")


def extract_scope_anchor_detailed(text: str) -> tuple[str, list[str]]:
    """Extract filled `路径锚点` value from preamble before first H2.
    Returns (anchor, issues). Placeholder values (including `<课题名>/<线目录>`) yield ('', []).
    Conflicting duplicate declarations yield ('', [issue])."""
    doc = parse_markdown(text, strip_comments=True)
    found: list[str] = []
    seen_ci: set[str] = set()
    for b in doc.blocks:
        if b.kind == "heading" and b.level >= 2:
            break
        if b.kind in _NON_CONTENT_BLOCK_KINDS:
            continue
        for ln in b.lines:
            s = _render_header_visible_text(re.sub(r"^(?:>\s*)+", "", ln).strip()).strip()
            m = re.match(r"^(?:[-*+]\s+)?(?:路径锚点|项目路径标识|Scope\s*Anchor)\s*[:：]\s*(.*)$", s, re.I)
            if m:
                val = m.group(1).strip(" \t`*")
                if (
                    not val
                    or PLACEHOLDER_RE.search(val)
                    or PLACEHOLDER_SPAN_RE.search(val)
                    or _ANGLE_PLACEHOLDER_RE.search(val)
                ):
                    continue
                if val.casefold() not in seen_ci:
                    seen_ci.add(val.casefold())
                    found.append(val)
    if len(found) > 1:
        return "", [f"入口存在多个相互矛盾的路径锚点声明（{' / '.join(found[:4])}），请仅保留唯一有效路径锚点"]
    return (found[0], []) if found else ("", [])


def extract_scope_anchor(text: str) -> str:
    """Extract filled `路径锚点` value from preamble before first H2, or '' if absent/placeholder/ambiguous."""
    anchor, _ = extract_scope_anchor_detailed(text)
    return anchor


def extract_tldr_info(agents_text: str, today: date) -> TldrInfo:
    doc = parse_markdown(agents_text)
    start_b_idx: Optional[int] = None
    for idx, b in enumerate(doc.blocks):
        if b.kind in _NON_CONTENT_BLOCK_KINDS:
            continue
        if b.kind == "heading" and b.level == 2:
            if re.search(r"TL;DR", b.title, re.I):
                start_b_idx = idx
            break
        if re.search(r"TL;DR", b.visible_text(include_code=True), re.I):
            start_b_idx = idx
            break

    if start_b_idx is None:
        return TldrInfo(exists=False, unfilled=True, latest_date=None, raw_text="")

    tldr_blocks: list[Block] = []
    first_blk = doc.blocks[start_b_idx]
    for b in doc.blocks[start_b_idx:]:
        if b is not first_blk and b.kind == "heading" and b.level == 2:
            break
        if b.kind == "paragraph" and any(re.match(r"^---\s*$", ln) for ln in b.lines):
            # Keep any lines in this paragraph before `---`
            pre_hr = []
            pre_inlines = []
            for ln, sp in zip(b.lines, b.line_inlines):
                if re.match(r"^---\s*$", ln):
                    break
                pre_hr.append(ln)
                pre_inlines.append(sp)
            if pre_hr:
                tldr_blocks.append(
                    Block(
                        kind="paragraph",
                        start_line=b.start_line,
                        end_line=b.start_line + len(pre_hr),
                        lines=tuple(pre_hr),
                        line_inlines=tuple(pre_inlines),
                    )
                )
            break
        tldr_blocks.append(b)

    content_blocks = [
        b for b in tldr_blocks if b.kind not in _NON_CONTENT_BLOCK_KINDS
    ]
    raw_text = "\n".join(b.raw_text for b in content_blocks)
    vis_non_code_lines: list[str] = []
    vis_with_code_lines: list[str] = []
    for b in content_blocks:
        if b.kind == "heading":
            vis_non_code_lines.append(" ".join(b.visible_lines(include_code=False)))
            vis_with_code_lines.append(b.lines[0])
        else:
            vis_non_code_lines.extend(b.visible_lines(include_code=False))
            vis_with_code_lines.extend(b.visible_lines(include_code=True))

    vis_with_code = "\n".join(vis_with_code_lines)
    vis_non_code = "\n".join(vis_non_code_lines)
    has_empty_field = any(EMPTY_TLDR_FIELD_RE.match(ln) for ln in vis_with_code_lines)
    unfilled = not vis_with_code.strip() or bool(PLACEHOLDER_RE.search(vis_non_code) or has_empty_field)
    tldr_date = latest_date(strip_placeholder_spans(vis_non_code), today)
    return TldrInfo(exists=True, unfilled=unfilled, latest_date=tldr_date, raw_text=raw_text)


# =====================================================================
# Entrypoint 5: 读决策表 (Decision Registry Table Parsing)
# =====================================================================


@dataclass(frozen=True)
class DecisionRow:
    disp_id: str
    norm_id: str
    status: str
    raw_replaces: str
    raw_replaced_by: str
    replaces_ids: tuple[str, ...]
    replaced_by_ids: tuple[str, ...]


@dataclass(frozen=True)
class DecisionTable:
    section_title: str
    header_cols: tuple[str, ...]
    has_status_col: bool
    has_replaces_col: bool
    has_replaced_by_col: bool
    rows: tuple[DecisionRow, ...]


def normalize_decision_id(tok: str) -> str:
    m = re.match(r"^([A-Za-z]+)-?0*(\d+)([A-Za-z0-9]*)$", tok.strip())
    if not m:
        return tok.strip().upper()
    return f"{m.group(1).upper()}-{int(m.group(2))}{m.group(3).upper()}"


def _parse_decision_ids(val: str) -> tuple[str, ...]:
    v = val.strip(" *`")
    if v.lower() in EMPTY_CELL_VALUES or PLACEHOLDER_RE.search(v):
        return ()
    return tuple(normalize_decision_id(t) for t in DECISION_ID_RE.findall(v))


def _extract_tables_from_blocks(section_title: str, tbl_blocks: list[Block]) -> list[DecisionTable]:
    tables: list[DecisionTable] = []
    cur_header: Optional[list[str]] = None
    in_dec = False
    id_col = 0
    st_col: Optional[int] = None
    rep_col: Optional[int] = None
    rep_by_col: Optional[int] = None
    cur_rows: list[DecisionRow] = []

    def _flush() -> None:
        nonlocal cur_header, in_dec, cur_rows
        if in_dec and cur_header is not None:
            tables.append(
                DecisionTable(
                    section_title=section_title,
                    header_cols=tuple(cur_header),
                    has_status_col=st_col is not None,
                    has_replaces_col=rep_col is not None,
                    has_replaced_by_col=rep_by_col is not None,
                    rows=tuple(cur_rows),
                )
            )
        cur_header = None
        in_dec = False
        cur_rows = []

    for pos, b in enumerate(tbl_blocks):
        if b.is_separator:
            continue
        next_is_sep = (
            pos + 1 < len(tbl_blocks)
            and tbl_blocks[pos + 1].is_separator
            and tbl_blocks[pos + 1].start_line <= b.start_line + 2
        )
        clean_cells = [c.strip(" *`") for c in b.cells]
        if cur_header is None or next_is_sep:
            if in_dec and next_is_sep:
                _flush()
            if any(c.upper() in ("ID", "编号", "决策ID") for c in clean_cells):
                cur_header = clean_cells
                in_dec = True
                id_col = 0
                st_col = rep_col = rep_by_col = None
                for ci, cname in enumerate(clean_cells):
                    cu = cname.upper()
                    if cu in ("ID", "编号", "决策ID"):
                        id_col = ci
                    elif cname in ("状态", "Status", "STATUS"):
                        st_col = ci
                    elif "取代了谁" in cname or cname in ("取代", "Supersedes"):
                        rep_col = ci
                    elif "被谁取代" in cname or cname in ("被取代", "Superseded by"):
                        rep_by_col = ci
                cur_rows = []
            elif next_is_sep:
                in_dec = False
            continue

        if not in_dec or cur_header is None:
            continue

        n_head = len(cur_header)
        raw_id = clean_cells[id_col] if id_col < len(clean_cells) else ""
        if not raw_id or raw_id.startswith("【") or PLACEHOLDER_RE.search(raw_id):
            continue
        raw_st = (clean_cells[st_col] if st_col is not None and st_col < len(clean_cells) else "").upper()

        def _get_tail(col_idx: Optional[int]) -> str:
            if col_idx is None:
                return ""
            if len(clean_cells) >= n_head and col_idx >= n_head - 2:
                return clean_cells[col_idx - n_head]
            return clean_cells[col_idx] if col_idx < len(clean_cells) else ""

        raw_rep = _get_tail(rep_col)
        raw_rep_by = _get_tail(rep_by_col)
        cur_rows.append(
            DecisionRow(
                disp_id=raw_id,
                norm_id=normalize_decision_id(raw_id),
                status=raw_st,
                raw_replaces=raw_rep,
                raw_replaced_by=raw_rep_by,
                replaces_ids=_parse_decision_ids(raw_rep),
                replaced_by_ids=_parse_decision_ids(raw_rep_by),
            )
        )

    _flush()
    return tables


def parse_decision_tables(agents_text: str, *, all_sections: bool = True) -> list[DecisionTable]:
    """Extract decision registry tables from §3.5 / '决策登记表' sections (and stray decision tables elsewhere when all_sections=True)."""
    doc = parse_markdown(agents_text)
    sections: list[tuple[str, list[Block]]] = []
    covered_lines: set[int] = set()
    i = 0
    nb = len(doc.blocks)
    while i < nb:
        b = doc.blocks[i]
        if b.kind == "heading" and b.level in (2, 3):
            if re.match(r"^3\.5(?:\.(?!\d)|\s|$)", b.title) or "决策登记表" in b.title:
                sec_lvl = b.level
                sec_title = b.title
                tbls: list[Block] = []
                j = i + 1
                while j < nb:
                    bj = doc.blocks[j]
                    if bj.kind == "heading" and bj.level <= sec_lvl:
                        break
                    if bj.kind == "table_row":
                        tbls.append(bj)
                        covered_lines.add(bj.start_line)
                    j += 1
                sections.append((sec_title, tbls))
                if not all_sections:
                    break
                i = j
                continue
        i += 1

    out: list[DecisionTable] = []
    for stitle, tbls in sections:
        out.extend(_extract_tables_from_blocks(stitle, tbls))

    if all_sections:
        other_tbls = [b for b in doc.blocks if b.kind == "table_row" and b.start_line not in covered_lines]
        for cand in _extract_tables_from_blocks("(其他节)", other_tbls):
            if cand.has_replaces_col or cand.has_replaced_by_col:
                out.append(cand)
    return out


# =====================================================================
# Entrypoint 6: 读看板行 (AGENTS.md §4 Task Board Parsing)
# =====================================================================


@dataclass(frozen=True)
class BoardItem:
    checked: bool
    is_template: bool
    raw_body: str
    non_code_body: str
    sub_items: tuple[tuple[bool, str, str], ...] = ()  # (checked, raw_body, non_code_body)


def is_template_task_body(body: str) -> bool:
    s = body.strip()
    if not s:
        return True
    if PLACEHOLDER_RE.search(s):
        return True
    if re.search(r"(?<![A-Za-z0-9-])T[xyz](?![A-Za-z0-9-])", s) and re.search(r"示例|例[:：\s]", s):
        return True
    return False


def parse_board_items(agents_or_sec4: str) -> list[BoardItem]:
    """Parse task checkbox lines from AGENTS.md §4 (or a standalone §4 snippet) using block AST."""
    doc = parse_markdown(agents_or_sec4)
    sec4_blocks = extract_section_blocks(doc, "4", {"任务看板", "下一步任务看板", "Next Task Board"})
    target_blocks = sec4_blocks if sec4_blocks else list(doc.blocks)

    items: list[BoardItem] = []
    box_line_re = re.compile(r"^\s*[-*+]\s*\[([ xX]?)\](.*)$")
    inline_split_re = re.compile(r"\s+[-*+]\s*\[([ xX]?)\]")

    for b in target_blocks:
        if b.kind != "list_item":
            continue
        vis_with_code = b.visible_lines(include_code=True)
        vis_no_code = b.visible_lines(include_code=False)
        for ln_code, ln_nocode in zip(vis_with_code, vis_no_code):
            if _col_indent(ln_code) >= 4:
                continue
            m_code = box_line_re.match(ln_code)
            m_nocode = box_line_re.match(ln_nocode)
            if not m_code or not m_nocode:
                continue
            parts_code = inline_split_re.split(m_code.group(2))
            parts_nocode = inline_split_re.split(m_nocode.group(2))
            sub_code = [(m_code.group(1), parts_code[0])]
            for k in range(1, len(parts_code), 2):
                sub_code.append((parts_code[k], parts_code[k + 1]))
            sub_nocode = [(m_nocode.group(1), parts_nocode[0])]
            for k in range(1, len(parts_nocode), 2):
                sub_nocode.append((parts_nocode[k], parts_nocode[k + 1]))

            subs: list[tuple[bool, str, str]] = []
            for idx_sub, (box, body_code) in enumerate(sub_code):
                body_nc = sub_nocode[idx_sub][1] if idx_sub < len(sub_nocode) else body_code
                subs.append((box in ("x", "X"), body_code, body_nc))

            line_body_code = m_code.group(2)
            line_body_nc = m_nocode.group(2)
            items.append(
                BoardItem(
                    checked=m_code.group(1) in ("x", "X"),
                    is_template=is_template_task_body(line_body_code),
                    raw_body=line_body_code,
                    non_code_body=line_body_nc,
                    sub_items=tuple(subs),
                )
            )
    return items


# =====================================================================
# Entrypoint 7: 协作规矩文件版本与正文哈希校验 (assets/协作规矩.md)
# =====================================================================

RULES_FILENAME = "协作规矩.md"
RULES_HEADER_RE = re.compile(
    r"^<!--\s*multi-agent-project\s+协作规矩\s+v(\d+\.\d+\.\d+)\s+sha256=([0-9a-fA-F]{64})\s*-->$"
)
RULES_REQUIRED_SECTIONS: tuple[str, ...] = (
    "一、谁改哪里",
    "二、卡面规矩",
    "三、通用铁律",
    "四、执行方须知",
    "五、复核方须知",
    "六、主控须知",
)


def parse_semver(ver: str) -> tuple[int, ...]:
    parts: list[int] = []
    for tok in ver.strip().lstrip("vV").split("."):
        m = re.match(r"^(\d+)", tok)
        parts.append(int(m.group(1)) if m else 0)
    return tuple(parts)


def _normalize_rules_text(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def compute_rules_body_sha256(text: str, *, has_header: bool = True) -> str:
    """Compute SHA-256 of 协作规矩.md body (everything after line 1 when has_header=True, normalized to LF)."""
    norm = _normalize_rules_text(text)
    if has_header:
        _, sep, body = norm.partition("\n")
        target = body if sep else ""
    else:
        target = norm
    return hashlib.sha256(target.encode("utf-8")).hexdigest()


def stamp_rules_header(text: str, version: str) -> str:
    """Generate or refresh line 1 `<!-- multi-agent-project 协作规矩 vX.Y.Z sha256=<body_hash> -->` with LF."""
    norm = _normalize_rules_text(text)
    first_line, sep, rest = norm.partition("\n")
    if first_line.lstrip().startswith("<!--") and "协作规矩" in first_line:
        body = rest if sep else ""
    else:
        body = norm
    if body and not body.endswith("\n"):
        body += "\n"
    sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    ver_clean = version.strip().lstrip("vV")
    return f"<!-- multi-agent-project 协作规矩 v{ver_clean} sha256={sha} -->\n{body}"


def verify_rules_file(path: Path, min_version: str, display_path: Optional[str] = None) -> tuple[bool, str]:
    """Verify that <docs_dir>/协作规矩.md exists, version >= min_version, and body SHA-256 matches line 1."""
    disp = display_path or path.name
    if not path.is_file():
        return (
            False,
            f"未找到 {disp}（旧项目可运行 python scripts/upgrade.py 升级，新项目请从技能 assets/协作规矩.md 复制）",
        )
    try:
        raw = path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return False, f"{disp} 读取失败：{exc}"

    norm = _normalize_rules_text(raw)
    first_line, sep, body = norm.partition("\n")
    m = RULES_HEADER_RE.match(first_line.strip())
    if not m or not sep:
        return False, f"{disp} 首行缺少标准版本与哈希标记（被改过或格式不符）"

    file_ver, decl_sha = m.group(1), m.group(2).lower()
    actual_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    issues: list[str] = []
    if parse_semver(file_ver) < parse_semver(min_version):
        issues.append(f"版本低于脚本版本（v{file_ver} < v{min_version.lstrip('vV')}，请运行 python scripts/upgrade.py 更新）")
    if actual_sha != decl_sha:
        issues.append(
            f"正文哈希与第一行不符（被改过：首行 {decl_sha[:12]}… vs 实测 {actual_sha[:12]}…；项目例外请写进 AGENTS.md §5“本项目例外”）"
        )
    if issues:
        return False, f"{disp}：" + "；".join(issues)
    return True, f"v{file_ver}（sha256={actual_sha[:12]}…）"


CARDS_TABLE_REQUIRED_COLS: tuple[str, ...] = ("编号", "任务名", "状态")


def is_cards_table_header(cells: Sequence[str]) -> bool:
    """Return True iff 3 distinct header cells contain '编号', '任务名', and '状态' (ignoring Markdown formatting)."""
    cleaned: list[str] = []
    for c in cells:
        s = re.sub(r"<!--.*?-->", "", c, flags=re.S)
        s = re.sub(r"[*_~`\s]+", "", s)
        cleaned.append(s)
    if len(cleaned) < len(CARDS_TABLE_REQUIRED_COLS):
        return False

    def _match(req_idx: int, used: set[int]) -> bool:
        if req_idx == len(CARDS_TABLE_REQUIRED_COLS):
            return True
        kw = CARDS_TABLE_REQUIRED_COLS[req_idx]
        for col_idx, cell_txt in enumerate(cleaned):
            if col_idx not in used and kw in cell_txt:
                used.add(col_idx)
                if _match(req_idx + 1, used):
                    return True
                used.remove(col_idx)
        return False

    return _match(0, set())


def has_legacy_rules_table_in_index(index_text: str) -> bool:
    """Return True if index_text still contains the legacy '谁改卡面哪里' permission table outside code/comments."""
    if not index_text or not index_text.strip():
        return False
    doc = parse_markdown(index_text)
    blocks = doc.blocks

    # 1) Explicit '谁改卡面哪里' / '谁改哪里' followed by a table row before the next level<=2 heading
    for idx, b in enumerate(blocks):
        vis = b.visible_text(include_code=False)
        if "谁改卡面哪里" in vis or (b.kind in ("heading", "paragraph") and "谁改哪里" in vis):
            for nb in blocks[idx:]:
                if nb is not b and nb.kind == "heading" and nb.level <= 2:
                    break
                if nb.kind == "table_row":
                    return True

    # 2) Any non-cards table header containing both '执行方' and ('复核方' or '主控')
    for idx, b in enumerate(blocks):
        if b.kind != "table_row" or b.is_separator:
            continue
        if idx + 1 >= len(blocks) or blocks[idx + 1].kind != "table_row" or not blocks[idx + 1].is_separator:
            continue
        if is_cards_table_header(b.cells):
            continue
        cleaned_cells = [
            re.sub(r"[*_~`\s]+", "", re.sub(r"<!--.*?-->", "", c, flags=re.S)) for c in b.cells
        ]
        joined_hdr = "|".join(cleaned_cells)
        if "执行方" in joined_hdr and ("复核方" in joined_hdr or "主控" in joined_hdr):
            return True
    return False


def _cli_main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="handoff_lib 维护工具（生成或校验 协作规矩.md 首行哈希）")
    parser.add_argument("--stamp-rules", metavar="FILE", help="计算正文 SHA-256 并写入 FILE 第一行（UTF-8 LF）")
    parser.add_argument("--rules-version", default="0.6.1", help="写入首行的规矩版本号（默认 0.6.1）")
    parser.add_argument("--verify-rules", metavar="FILE", help="校验 FILE 的首行版本与正文 SHA-256")
    parser.add_argument("--version", "-V", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    if args.stamp_rules:
        fp = Path(args.stamp_rules)
        stamped = stamp_rules_header(fp.read_bytes().decode("utf-8-sig"), args.rules_version)
        fp.write_bytes(stamped.encode("utf-8"))
        print(stamped.splitlines()[0])
        return 0
    if args.verify_rules:
        fp = Path(args.verify_rules)
        ok, msg = verify_rules_file(fp, args.rules_version, display_path=str(fp))
        print(("PASS: " if ok else "FAIL: ") + msg)
        return 0 if ok else 1
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
