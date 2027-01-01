#!/usr/bin/env python3
"""Workspace-scoped Mirasim child-session lifecycle manager.

Safely cleans up obsolete child sessions belonging to a SINGLE workspace after task
closure or rework/review supersession. Defaults to `--dry-run` (read-only preview) and
requires explicit `--apply` to execute `--action delete` (default) or `--action archive`.

Hardcoded 5 Fail-Closed Anti-Accidental-Deletion Guardrails:
  1. Workspace + Spawned-Child Only:
     - Session canonical `workdir` MUST equal target `--workspace` canonical path
       (paths containing NUL bytes fail closed).
     - Exact raw `sessionKey` is required without whitespace stripping; keys with leading/
       trailing whitespace, any Unicode `Cc` control character (ASCII C0/DEL and C1
       U+0080–U+009F), or leading `-` (option-like strings) are protected fail-closed as
       `malformed_session_entry`.
     - When `--source managed` is explicitly requested, any returned session carrying an
       explicit `"source"` key whose value is not `"managed"` (including explicit `null`)
       is rejected fail-closed as `source_mismatch`.
     - Top-level sessions without `spawnedFrom` / `spawned.from` are STRICTLY protected as
       `top_level_session`, even if their `sessionKey`/`clientRef` appears in a
       workspace ledger.
     - Only exact `sessionKey` or exact structured `clientRef` (with no conflicting
       `sessionKey`) establishes confirmed ledger ownership. `preview`/`title` text
       quotations of `[dispatch_ref:...]`/`[review_ref:...]` are NEVER treated as
       valid deletion ownership and are explicitly protected (`quoted_ref_only`).
     - Protects ALL current-session identities from BOTH `--current-session` AND
       `MIRASIM_SESSION_KEY` (never lets one drop the other), and NEVER targets any
       session referenced as another session's `spawnedFrom` / `spawned.from` parent in
       the visible session listing.
     - Guardrail precedence is fixed: `malformed_session_entry` (pre-scan key/dup) >
       `current_session` > `is_parent_session` > `other_workspace` / `malformed_session_entry`
       (NUL workdir) > `source_mismatch` > `spawned_from_conflict` / `top_level_session` >
       Guardrail 2 > Guardrail 3 (`card_filter_mismatch` before `open_card_active_session` /
       `unconfirmable_card_status`) > Guardrail 4.
  2. Terminal State Only:
     - Accepts explicit terminal `phase` in `{"completed", "incomplete", "failed"}`
       (under an explicit terminal `phase`, missing/`None`/empty/whitespace-only `runState`
       is treated as unset for backward compatibility), OR (matching Mirasim
       `sessions --full` where finished sessions omit `phase`) `phase is None` with
       explicit `runState` in `{"completed", "incomplete", "failed"}`.
     - Rejects any session where `running` or `streaming` is present and not strictly
       `None`/`False`, or where `settled` is present and not strictly `None`/`True`
       (e.g. `False`, `0`, `1`, `"false"`, `"true"`, `{}`, `[]`), active/non-empty
       non-terminal/non-string `runState`, non-empty `interactions`/`pendingInteractions`,
       explicit non-terminal/non-string `phase`, or both `phase` and `runState` missing/empty.
     - Rejects malformed non-string/non-null `spawnedFrom`, non-dict/non-null `spawned`,
       or non-string/non-null `spawned.from` fail-closed (`spawned_from_conflict`) while
       still protecting any valid parent session reference.
  3. Definitely Useless Only:
     - Loads THIS workspace's dispatch/review ledgers BEFORE any host calls; any
       corrupted, duplicate-key JSON, NUL-path, unreadable, or structurally invalid
       existing ledger file fails closed immediately (`ok=false`, `errors[]` with
       `reason="ledger_corrupted"`, 0 host calls).
     - Resolves live card files (including `_归档/`), requiring a unique visible
       `进度回写` section with a uniquely parsed status line (`✅已收口` or `🗄️作废`
       for live bindings; live bindings with missing/unparseable card status fail closed as
       `open_card_active_session`, while obsolete/history bindings lacking a uniquely parsed
       workspace card fail closed as `unconfirmable_card_status`).
     - Eligible ONLY if ALL linked ledger bindings/cards are confirmed safe/obsolete
       (every live non-obsolete binding belongs to a confirmed closed/voided card, and
       zero live `pending` bindings exist).
     - Explicit `--card <C>` ONLY narrows scope (`card_filter_mismatch` for non-matching
       sessions); it NEVER bypasses open-card, active-session, or multi-card protection.
       Explicit blank/empty `--card` arguments (e.g. `""`, `", "`) are rejected fail-closed.
  4. Worktree Protection (`session delete-info` + listing-item cross-check + per-item pre-apply re-verify):
     - Queries `sessions --cwd <WS> --full` across ALL sources by default (`--source all`,
       preserving complete cross-source parent visibility) with an independent generous
       list timeout (`--list-timeout`, default `max(60, --timeout)` seconds). Explicit
       `--source managed` opts into Mira-managed sessions only without fuzzy auto-fallback
       (and rejects any returned item with explicit non-`"managed"` `source`).
     - Rejects duplicate-key JSON, non-finite JSON values (including `NaN`/`Infinity` and
       overflowing float literals like `1e999`), and error envelopes (`ok !== true`,
       `success !== true`, or non-empty `error`) from `sessions` and `delete-info`.
     - Calls `mirasim ui-cli [--port N] session delete-info --session <KEY>` for EVERY
       candidate passing Guardrails 1–3 (in BOTH `--dry-run` and `--apply`), executing
       read-only probes concurrently (`--workers`, default 6) with at most 1 retry strictly
       on read-only timeout (`rc == 124`), enforcing Windows `CREATE_SUSPENDED` + Job Object
       atomic descendant containment / POSIX process-group termination on timeout, and
       reassembling outputs in exact `raw_sessions` index order. Internal worker exceptions
       (both initial and final probes) are recorded in `errors[]` (`ok=false`).
     - In `--apply` mode, immediately before EACH candidate's mutation, runs a fresh
       single-shot `delete-info` probe, then re-lists sessions, and FINALLY re-loads local
       ledgers & live card files after all network waits complete; verifies full snapshot
       stability (phase/runState/spawnedFrom/card/reason/all linked ledger entries unchanged).
       Any changed/unconfirmable candidate is moved to `protected` with 0 mutation issued.
       (Mutations are NEVER auto-retried and NEVER pass `--remove-worktree`; a tiny host-side
       non-atomic window remains between the final read-only probe return and host mutation
       handling because `ui-cli` lacks server-side CAS.)
     - Fail-closed: protects on non-zero rc, non-dict/error/duplicate-key/non-finite JSON,
       session key mismatch, missing/whitespace/non-empty/non-string `worktreePath`, OR any
       worktree indicator already present on the session listing item itself.
  5. Structured Audit JSON:
     - Disables argparse long-option abbreviations (`allow_abbrev=False`) so `--ap` or
       `--purge-n` can NEVER trigger destructive modes.
     - ALWAYS emits strict RFC 8259 structured audit JSON (`allow_nan=False`, including
       top-level `source` on all normal and early-exit paths: CLI parse errors, validation
       failures, NUL paths, thread-pool/worker failures, corrupted ledgers, and malformed
       entries) detailing `scanned`, `candidates`, `executed`, `protected` (with exact
       reason/detail/card/phase and raw JSON `runState`), and `errors`.
     - In `--apply` mode, audits host `delete`/`archive` JSON receipts even when `rc == 0`:
       structured failure payloads (present `ok !== true`, present `success !== true`,
       non-empty `error`, `deleted === false`, `archived === false`) are recorded as
       `host_action_failed`; blank stdout, non-JSON/duplicate-key/non-finite/non-object
       payloads, receipts lacking explicit positive confirmation (`ok: true`, `success: true`,
       or current-action `deleted: true` / `archived: true`), receipts where any present
       `sessionKey`/`session_key`/`key`/`id` is not a non-empty string equal to target
       `sessionKey`, receipts containing the opposite action field (`archived` for delete,
       `deleted` for archive), OR receipts where the current-action field (`deleted` for
       delete, `archived` for archive) is present and is neither strict boolean `true` nor a
       non-empty string equal to target `sessionKey` (e.g. `null`, `0`, `1`, `{}`, `[]`, or
       wrong key) are recorded as `host_action_unconfirmed` in `errors[]` and NEVER counted
       in `executed[]`.

Pure Python 3.10+ standard library; cross-platform; preserves Windows mapped drive letters
(`X:\\...`) for `--cwd` unless `--expand-unc` is explicitly passed.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import ctypes
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

DEFAULT_PORT = 4970
DEFAULT_STATE_DIR = Path.home() / ".mirasim"
CLI_TIMEOUT_SEC = 20
LIST_SESSIONS_TIMEOUT_SEC = 60
MIN_TIMEOUT_SEC = 1
MAX_TIMEOUT_SEC = 600
DEFAULT_DELETE_INFO_WORKERS = 6
MAX_DELETE_INFO_WORKERS = 16
DELETE_INFO_TIMEOUT_RETRIES = 1
DELETE_INFO_RETRY_BACKOFF_SEC = 0.25
VALID_SESSION_SOURCES: tuple[str, ...] = ("all", "managed")

TERMINAL_PHASES: frozenset[str] = frozenset({"completed", "done", "incomplete", "failed"})
ACTIVE_RUN_STATES: frozenset[str] = frozenset({
    "running",
    "streaming",
    "active",
    "in_progress",
    "starting",
    "queued",
    "waiting",
    "waiting_input",
    "waiting_permission",
    "pending",
})
OBSOLETE_LEDGER_STATUSES: frozenset[str] = frozenset({"voided", "superseded", "failure"})
ACTIVE_LEDGER_STATUSES: frozenset[str] = frozenset({"success", "pending"})

OPEN_CARD_MARKERS: tuple[str, ...] = (
    "⬜",
    "⏳",
    "🟡",
    "🔵",
    "⛔",
    "🟠",
    "⏸",
    "可派",
    "执行中",
    "待复核",
    "待收口",
    "退回",
    "待裁定",
    "暂缓",
)
EXACT_CLOSED_STATUS_RE = re.compile(
    r"^(?:✅[ \t]*已收口|🗄\ufe0f?[ \t]*作废)(?:[ \t]*(?:[（(][^）)\n]*[）)]|[—–\-|｜:：].*))?$"
)
CLOSED_NEGATION_TOKENS: tuple[str, ...] = (
    "尚未",
    "未收口",
    "未作废",
    "暂未",
    "拟作废",
    "待作废",
    "不作废",
    "非已收口",
    "不是已收口",
    "不是作废",
    "撤销收口",
    "取消作废",
)

DISPATCH_REF_RE = re.compile(r"\[dispatch_ref:([^\]\s]+)\]")
REVIEW_REF_RE = re.compile(r"\[review_ref:([^\]\s]+)\]")
ARCHIVED_INDEX_FILENAME = "归档索引.md"
CURRENT_SESSION_ENV_VARS: tuple[str, ...] = ("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION")


class _CliParseError(Exception):
    def __init__(self, message: str, returncode: int = 2) -> None:
        super().__init__(message)
        self.message = message
        self.returncode = returncode


class AuditArgumentParser(argparse.ArgumentParser):
    """ArgumentParser subclass that routes parse errors into structured audit JSON."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise _CliParseError(message, returncode=2)


@dataclass(frozen=True)
class LedgerEntry:
    kind: str  # "dispatch" | "review"
    fp: str
    card_id: str | None
    status: str
    session_key: str | None
    client_ref: str | None
    from_history: bool = False


@dataclass(frozen=True)
class CardStatusInfo:
    card_id: str
    path: str
    status_raw: str
    is_closed: bool
    archived: bool
    parse_ok: bool


def _has_embedded_nul(val: Any) -> bool:
    return isinstance(val, str) and "\x00" in val


def display_path(p: str | Path, *, expand_unc: bool = False) -> str:
    """Preserve Windows mapped drive letters (e.g. X:\\proj) unless --expand-unc is set."""
    raw = os.path.expanduser(str(p))
    if "\x00" in raw:
        raise ValueError("path contains embedded NUL byte")
    if expand_unc:
        try:
            return str(Path(raw).resolve())
        except (OSError, ValueError):
            return os.path.abspath(raw)
    return os.path.abspath(raw)


def canonical_path(p: str | Path) -> str:
    """Resolve symlinks/mapped drives for canonical equality checks."""
    raw = os.path.expanduser(str(p))
    if "\x00" in raw:
        raise ValueError("path contains embedded NUL byte")
    try:
        return str(Path(raw).resolve())
    except (OSError, ValueError):
        return os.path.abspath(raw)


def norm_canonical(p: str | Path) -> str:
    return os.path.normcase(os.path.normpath(canonical_path(p)))


def _validate_session_key(raw_skey: Any) -> tuple[str | None, str | None]:
    """Validate raw sessionKey strictly without whitespace stripping or mutation.

    Returns `(exact_key, error_detail)`. Rejects non-string, empty, leading/trailing whitespace,
    any Unicode `Cc` control character (ASCII C0/DEL and C1 U+0080-U+009F), and option-like
    keys starting with `-`.
    """
    if not isinstance(raw_skey, str) or not raw_skey:
        return None, f"missing non-empty string sessionKey (value={raw_skey!r})"
    if raw_skey != raw_skey.strip():
        return None, f"sessionKey {raw_skey!r} has leading/trailing whitespace (fail-closed)"
    if any(unicodedata.category(ch) == "Cc" for ch in raw_skey):
        return None, f"sessionKey {raw_skey!r} contains Unicode Cc control character (fail-closed)"
    if raw_skey.startswith("-"):
        return None, f"sessionKey {raw_skey!r} starts with '-' (option-like key rejected fail-closed)"
    return raw_skey, None


def resolve_mirasim_cmd(override: str | None = None) -> list[str]:
    if override:
        if "\x00" in override:
            raise SystemExit("[ERROR] 指定的 Mirasim CLI 路径包含非法 NUL 字节。")
        p = Path(override).expanduser()
        try:
            exists = p.exists()
        except (OSError, ValueError):
            exists = False
        if exists:
            if p.suffix.lower() == ".py":
                return [sys.executable, "-B", str(p)]
            return [str(p)]
        found = shutil.which(override)
        if found:
            return [found]
        raise SystemExit(f"[ERROR] 指定的 Mirasim CLI 不存在：{override}")

    env_override = os.environ.get("MIRASIM_CLI")
    if env_override:
        return resolve_mirasim_cmd(env_override)

    home_bin = Path.home() / ".mirasim" / "bin"
    if os.name == "nt":
        # Prefer direct native executable over `.cmd` batch wrapper when present
        candidates = (home_bin / "mirasim.exe", home_bin / "mirasim.cmd", home_bin / "mirasim")
    else:
        candidates = (home_bin / "mirasim",)

    for cand in candidates:
        if cand.is_file():
            return [str(cand)]

    which = shutil.which("mirasim")
    if which:
        return [which]

    raise SystemExit(
        "[ERROR] 未找到 Mirasim CLI（已探测 ~/.mirasim/bin/mirasim[.exe|.cmd] 与 PATH）；"
        "请确认已安装 Mirasim 或通过 --mirasim-bin 指定路径。"
    )


def _strict_no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Fail-closed JSON object_pairs_hook rejecting any duplicate keys inside an object."""
    obj: dict[str, Any] = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"duplicate JSON object key: {k!r}")
        obj[k] = v
    return obj


def _reject_nonfinite_json(token: str) -> Any:
    """Fail-closed JSON parse_constant rejecting NaN/Infinity/-Infinity."""
    raise ValueError(f"non-finite JSON constant not allowed: {token!r}")


def _parse_finite_float(raw: str) -> float:
    """Fail-closed JSON parse_float rejecting overflow to +/-Infinity (e.g. 1e999)."""
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"non-finite JSON float overflow: {raw!r}")
    return val


def parse_json_any(stdout: str) -> Any:
    text = stdout.strip()
    if not text:
        return None
    idx_obj = text.find("{")
    idx_arr = text.find("[")
    starts = [i for i in (idx_obj, idx_arr) if i >= 0]
    if not starts:
        return None
    start = min(starts)
    try:
        return json.loads(
            text[start:],
            object_pairs_hook=_strict_no_duplicate_keys,
            parse_constant=_reject_nonfinite_json,
            parse_float=_parse_finite_float,
        )
    except Exception:
        return None


def parse_json_strict(stdout: str) -> Any:
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(
            text,
            object_pairs_hook=_strict_no_duplicate_keys,
            parse_constant=_reject_nonfinite_json,
            parse_float=_parse_finite_float,
        )
    except Exception:
        return None


_WIN_JOB_API_READY = False
_WIN_K32: Any = None
_WIN_NTDLL: Any = None
_WIN_EXT_LIMIT_CLS: Any = None
_WIN_CREATE_SUSPENDED = 0x00000004

if os.name == "nt":
    try:
        import ctypes.wintypes as _wt

        class _WinIoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _WinJobBasicLimitInfo(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", _wt.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", _wt.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", _wt.DWORD),
                ("SchedulingClass", _wt.DWORD),
            ]

        class _WinJobExtLimitInfo(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _WinJobBasicLimitInfo),
                ("IoInfo", _WinIoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _k32.CreateJobObjectW.argtypes = [_wt.LPVOID, _wt.LPCWSTR]
        _k32.CreateJobObjectW.restype = _wt.HANDLE
        _k32.SetInformationJobObject.argtypes = [_wt.HANDLE, ctypes.c_int, _wt.LPVOID, _wt.DWORD]
        _k32.SetInformationJobObject.restype = _wt.BOOL
        _k32.AssignProcessToJobObject.argtypes = [_wt.HANDLE, _wt.HANDLE]
        _k32.AssignProcessToJobObject.restype = _wt.BOOL
        _k32.TerminateJobObject.argtypes = [_wt.HANDLE, _wt.UINT]
        _k32.TerminateJobObject.restype = _wt.BOOL
        _k32.CloseHandle.argtypes = [_wt.HANDLE]
        _k32.CloseHandle.restype = _wt.BOOL

        _ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        _ntdll.NtResumeProcess.argtypes = [_wt.HANDLE]
        _ntdll.NtResumeProcess.restype = ctypes.c_long

        _WIN_K32 = _k32
        _WIN_NTDLL = _ntdll
        _WIN_EXT_LIMIT_CLS = _WinJobExtLimitInfo
        _WIN_JOB_API_READY = True
    except Exception:
        _WIN_JOB_API_READY = False


def _create_win_kill_job() -> int | None:
    """Create a Windows Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE."""
    if not _WIN_JOB_API_READY or _WIN_K32 is None or _WIN_EXT_LIMIT_CLS is None:
        return None
    try:
        job = _WIN_K32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _WIN_EXT_LIMIT_CLS()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = _WIN_K32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            _WIN_K32.CloseHandle(job)
            return None
        return int(job)
    except Exception:
        return None


def _assign_win_job(job: int | None, proc: subprocess.Popen[str]) -> bool:
    if not job or not _WIN_JOB_API_READY or _WIN_K32 is None:
        return False
    try:
        proc_handle = getattr(proc, "_handle", None)
        if not proc_handle:
            return False
        return bool(_WIN_K32.AssignProcessToJobObject(job, int(proc_handle)))
    except Exception:
        return False


def _resume_win_process(proc: subprocess.Popen[str]) -> bool:
    if not _WIN_JOB_API_READY or _WIN_NTDLL is None:
        return False
    try:
        proc_handle = getattr(proc, "_handle", None)
        if not proc_handle:
            return False
        return int(_WIN_NTDLL.NtResumeProcess(int(proc_handle))) == 0
    except Exception:
        return False


def _close_win_job(job: int | None) -> None:
    if job and _WIN_JOB_API_READY and _WIN_K32 is not None:
        try:
            _WIN_K32.CloseHandle(job)
        except Exception:
            pass


def _terminate_process_tree(
    proc: subprocess.Popen[str],
    *,
    win_job: int | None = None,
    win_job_assigned: bool = False,
) -> bool:
    """Force-terminate a timed-out subprocess AND its full descendant tree (Job Object on Windows)."""
    terminated_tree = False
    if os.name == "nt":
        if win_job and win_job_assigned and _WIN_JOB_API_READY and _WIN_K32 is not None:
            try:
                if _WIN_K32.TerminateJobObject(win_job, 1):
                    terminated_tree = True
            except Exception:
                pass
        if not terminated_tree:
            try:
                tk = subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                    check=False,
                )
                terminated_tree = tk.returncode == 0
            except Exception:
                pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            terminated_tree = True
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=1)
    except Exception:
        pass
    for pipe in (proc.stdout, proc.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except Exception:
                pass
    return terminated_tree


def run_mirasim_json(
    mirasim_cmd: list[str],
    port: int,
    subargs: list[str],
    timeout_sec: int = CLI_TIMEOUT_SEC,
    strict: bool = False,
) -> tuple[int, Any, str, str]:
    cmd = [*mirasim_cmd, "ui-cli", "--port", str(port), *subargs]
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }

    win_job = _create_win_kill_job() if os.name == "nt" else None
    use_suspended = bool(os.name == "nt" and win_job is not None and _WIN_JOB_API_READY)
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if use_suspended:
            flags |= _WIN_CREATE_SUSPENDED
        popen_kwargs["creationflags"] = flags
    else:
        popen_kwargs["start_new_session"] = True

    win_job_assigned = False
    try:
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except (OSError, ValueError) as exc:
            return 127, None, "", str(exc)

        if use_suspended:
            # Atomic containment: assign process to Job Object BEFORE any instruction runs
            win_job_assigned = _assign_win_job(win_job, proc)
            if not win_job_assigned:
                _terminate_process_tree(proc, win_job=win_job, win_job_assigned=False)
                return 127, None, "", "failed to assign suspended process to Windows Job Object (blocked fail-closed)"
            if not _resume_win_process(proc):
                _terminate_process_tree(proc, win_job=win_job, win_job_assigned=True)
                return 127, None, "", "failed to resume suspended process after Job Object assignment"
        elif win_job is not None:
            win_job_assigned = _assign_win_job(win_job, proc)

        try:
            stdout_s, stderr_s = proc.communicate(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            killed = _terminate_process_tree(proc, win_job=win_job, win_job_assigned=win_job_assigned)
            kill_note = "" if killed else " (descendant kill unconfirmed)"
            return 124, None, "", f"timeout after {timeout_sec}s{kill_note}"
        except Exception as exc:
            _terminate_process_tree(proc, win_job=win_job, win_job_assigned=win_job_assigned)
            return 127, None, "", f"{type(exc).__name__}: {exc}"
    finally:
        _close_win_job(win_job)

    stdout_s = stdout_s or ""
    stderr_s = stderr_s or ""
    parsed = parse_json_strict(stdout_s) if strict else parse_json_any(stdout_s)
    return int(proc.returncode if proc.returncode is not None else 1), parsed, stdout_s.strip(), stderr_s.strip()


def _extract_sessions_list_strict(parsed: Any) -> tuple[list[Any] | None, str | None]:
    """Validate `sessions --full` JSON payload fail-closed against error envelopes."""
    if isinstance(parsed, list):
        return parsed, None
    if isinstance(parsed, dict):
        if "ok" in parsed and parsed["ok"] is not True:
            return None, f"sessions response envelope reported ok={parsed['ok']!r}"
        if "success" in parsed and parsed["success"] is not True:
            return None, f"sessions response envelope reported success={parsed['success']!r}"
        err_val = parsed.get("error")
        if err_val is not None and err_val != "":
            return None, f"sessions response envelope reported error={err_val!r}"
        if isinstance(parsed.get("sessions"), list):
            return parsed["sessions"], None
    return None, "invalid JSON schema from `sessions --full`"


def _list_workspace_sessions(
    mirasim_cmd: list[str],
    port: int,
    ws_display: str,
    *,
    timeout_sec: int,
    source: str = "all",
) -> tuple[int, list[Any] | None, str]:
    """Fetch workspace sessions for explicit `source` (`all` or `managed`) with strict envelope validation."""
    subargs = ["sessions", "--cwd", ws_display]
    if source == "managed":
        subargs.extend(["--source", "managed"])
    subargs.append("--full")
    rc, parsed, out_s, err_s = run_mirasim_json(
        mirasim_cmd,
        port,
        subargs,
        timeout_sec=timeout_sec,
        strict=True,
    )
    if rc != 0:
        return rc, None, err_s or out_s or "failed to list sessions"
    rows, schema_err = _extract_sessions_list_strict(parsed)
    if schema_err is not None or rows is None:
        return 0, None, schema_err or "invalid JSON schema from `sessions --full`"
    return 0, rows, ""


def _probe_delete_info(
    mirasim_cmd: list[str],
    port: int,
    skey: str,
    *,
    timeout_sec: int,
    max_timeout_retries: int = DELETE_INFO_TIMEOUT_RETRIES,
) -> tuple[int, Any, str, str]:
    """Read-only `session delete-info` probe with bounded retry strictly on timeout (rc=124)."""
    attempts = 1 + max(0, int(max_timeout_retries))
    last_res: tuple[int, Any, str, str] = (1, None, "", "delete-info not executed")
    for attempt in range(attempts):
        last_res = run_mirasim_json(
            mirasim_cmd,
            port,
            ["session", "delete-info", "--session", skey],
            timeout_sec=timeout_sec,
            strict=True,
        )
        if last_res[0] != 124:
            return last_res
        if attempt + 1 < attempts:
            time.sleep(DELETE_INFO_RETRY_BACKOFF_SEC)
    return last_res


def _extract_card_id_from_stem(stem: str) -> str:
    m = re.match(r"^([A-Za-z]+\d+[A-Za-z0-9-]*)(?:[_\-\s\.]|$)", stem)
    if m:
        return m.group(1)
    return stem.split("_", 1)[0].strip()


_ATX_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)|^ {0,3}#{2,3}进度回写")
_THEMATIC_BREAK_RE = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
_SETEXT_UNDERLINE_RE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
_LINK_REF_DEF_RE = re.compile(r'^ {0,3}\[[^\]\n]+\]:[ \t]*(?:<[^>\n]*>|[^\s<>]+)(?:[ \t]+(?:"[^"\n]*"|\'[^\'\n]*\'|\([^)\n]*\)))?[ \t]*$')
_LINK_REF_TITLE_ONLY_RE = re.compile(r'^ {0,3}(?:"[^"\n]*"|\'[^\'\n]*\'|\([^)\n]*\))[ \t]*$')
_HTML1_OPEN_RE = re.compile(r"^ {0,3}<(script|style|pre|textarea)(?:[ \t>]|$)", flags=re.IGNORECASE)
_HTML3_OPEN_RE = re.compile(r"^ {0,3}<\?")
_HTML4_OPEN_RE = re.compile(r"^ {0,3}<![A-Za-z]")
_HTML5_OPEN_RE = re.compile(r"^ {0,3}<!\[CDATA\[")
_EMPTY_LIST_ITEM_RE = re.compile(r"^ {0,3}(?:[-+*]|\d{1,9}[.)])(?:[ \t]+(?:[-+*]|\d{1,9}[.)]))*[ \t]*$")
_NON_EMPTY_LIST_INTERRUPT_RE = re.compile(r"^ {0,3}(?:[-+*]|1[.)])[ \t]+")
_PROGRESS_HEADING_TITLE_RE = re.compile(r"^进度回写(?:\b|\s|$|[（(：:—–\-\[【])")


class _MarkdownCommentFenceAmbiguityError(ValueError):
    """Raised when an open multi-line HTML comment contains a Markdown code fence delimiter."""


def _has_4_col_indent(line: str) -> bool:
    """Return True if a non-blank line has >= 4 columns of leading indentation (CommonMark 4-column tab stop)."""
    col = 0
    for ch in line:
        if ch == " ":
            col += 1
        elif ch == "\t":
            col += 4 - (col % 4)
        else:
            return col >= 4
    return False


def _parse_bq_prefix(line: str, max_depth: int | None = None) -> tuple[int, str]:
    """Strip up to `max_depth` CommonMark blockquote markers (`^ {0,3}>[ \\t]?`) with 4-col tab stops.

    Returns `(depth, inner)` where leading spaces/tabs of `inner` are materialized into exact spaces
    relative to the inner container's column 0 so `^ {0,3}` and `_has_4_col_indent` stay CommonMark-exact.
    """
    n = len(line)
    pos = 0
    col = 0
    pending_spaces = 0
    depth = 0
    while max_depth is None or depth < max_depth:
        indent = pending_spaces
        scan_pos = pos
        scan_col = col + pending_spaces
        while indent < 4 and scan_pos < n and line[scan_pos] in (" ", "\t"):
            w = 1 if line[scan_pos] == " " else (4 - (scan_col % 4))
            if indent + w >= 4:
                indent += w
                break
            indent += w
            scan_col += w
            scan_pos += 1
        if indent <= 3 and scan_pos < n and line[scan_pos] == ">":
            depth += 1
            pos = scan_pos + 1
            col = scan_col + 1
            pending_spaces = 0
            if pos < n and line[pos] == " ":
                pos += 1
                col += 1
            elif pos < n and line[pos] == "\t":
                tab_w = 4 - (col % 4)
                pos += 1
                col += 1
                pending_spaces = tab_w - 1
        else:
            break

    lead_spaces = pending_spaces
    cur_col = col + pending_spaces
    k = pos
    while k < n and line[k] in (" ", "\t"):
        if line[k] == " ":
            lead_spaces += 1
            cur_col += 1
        else:
            w = 4 - (cur_col % 4)
            lead_spaces += w
            cur_col += w
        k += 1
    return depth, (" " * lead_spaces) + line[k:]


def _has_closing_backticks_in_paragraph(
    lines: list[str],
    start_idx: int,
    tick_len: int,
    para_depth: int,
) -> bool:
    """Look ahead within the same paragraph (including blockquote lazy continuations) for exact `tick_len` backticks."""
    for nxt_line in lines[start_idx + 1 :]:
        nxt_depth, nxt_inner = _parse_bq_prefix(nxt_line)
        if nxt_inner.strip() == "":
            return False
        if nxt_depth > para_depth:
            return False
        if nxt_depth == para_depth and _SETEXT_UNDERLINE_RE.match(nxt_inner):
            return False
        if _ATX_HEADING_RE.match(nxt_inner) or _THEMATIC_BREAK_RE.match(nxt_inner):
            return False
        m_fence = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", nxt_inner)
        if m_fence:
            f_tok = m_fence.group(1)
            f_rest = m_fence.group(2)
            if not (f_tok[0] == "`" and "`" in f_rest):
                return False
        if (
            _HTML1_OPEN_RE.match(nxt_inner)
            or _HTML3_OPEN_RE.match(nxt_inner)
            or _HTML4_OPEN_RE.match(nxt_inner)
            or _HTML5_OPEN_RE.match(nxt_inner)
            or re.match(r"^ {0,3}<!--", nxt_inner)
        ):
            return False
        if _NON_EMPTY_LIST_INTERRUPT_RE.match(nxt_inner):
            return False
        s_pos = 0
        m_len = len(nxt_inner)
        while s_pos < m_len:
            idx = nxt_inner.find("`", s_pos)
            if idx == -1:
                break
            c_end = idx
            while c_end < m_len and nxt_inner[c_end] == "`":
                c_end += 1
            if c_end - idx == tick_len:
                return True
            s_pos = c_end
    return False


def _lex_markdown_lines(
    text: str,
    *,
    keep_fences: bool = False,
    fail_on_comment_fence_ambiguity: bool = False,
) -> list[str]:
    """Finite-state controlled CommonMark-subset lexer (1:1 line alignment, shared across 3 scripts).

    Supports:
      - Nested blockquotes (`>`, `>>`, `> >`, CommonMark 4-column tab stops) and blockquote lazy
        paragraph continuation lines (`> foo` / `bar` / `> ===` or `> ---`).
      - Multi-line backtick inline code spans within paragraphs (including blockquote lazy continuations).
      - Empty list items (top-level or inside nested blockquotes) resetting paragraph state cleanly.
      - Fenced code blocks (backtick 3+ / tilde 3+, max 3 leading spaces, top-level or inside
        blockquotes, auto-closed when enclosing blockquote ends, full block-state reset on close).
      - 4-space / 4-column-tab indented code blocks (top-level or inside blockquotes like `>     <!--`,
        starting after blank lines, ATX/Setext headings, thematic breaks, empty list items, link
        reference definitions, closed fences, closed Type-1/2/3/4/5 HTML blocks, or new deeper
        blockquote entry; never interrupting an open paragraph at the same or deeper level).
      - Raw HTML blocks: Type-1 (`<script>`/`<style>`/`<pre>`/`<textarea>`), Type-2 (`<!--`),
        Type-3 (`<?...?>`), Type-4 (`<![A-Za-z]...>`), Type-5 (`<![CDATA[...]]>`), top-level or
        inside blockquotes.
      - Single-line, multi-line, cross-section, and unclosed HTML comments outside code blocks,
        inline backtick code spans, and odd-backslash escapes (`\\`` / `\\<!--`), with optional
        fail-closed rejection when an open multi-line HTML comment crosses a code fence delimiter.
      - Always returns the exact same number of lines as `text.splitlines()`.
    """
    lines = text.splitlines()
    out: list[str] = []
    leaf_kind: str | None = None
    leaf_depth = 0
    fence_char = ""
    fence_len = 0
    html_tag: str | None = None
    html_close_seq: str | None = None
    in_comment = False
    comment_depth: int | None = None
    in_code_span_ticks = 0
    prev_link_ref_depth: int | None = None

    for line_idx, line in enumerate(lines):
        if leaf_kind == "fence":
            m_depth, rest = _parse_bq_prefix(line, max_depth=leaf_depth)
            if m_depth == leaf_depth:
                if re.match(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", rest):
                    leaf_kind = None
                    leaf_depth = 0
                    fence_char = ""
                    fence_len = 0
                    prev_link_ref_depth = None
                out.append(line if keep_fences else "")
                continue
            leaf_kind = None
            leaf_depth = 0
            fence_char = ""
            fence_len = 0
            prev_link_ref_depth = None

        if leaf_kind == "html1":
            m_depth, rest = _parse_bq_prefix(line, max_depth=leaf_depth)
            if m_depth == leaf_depth:
                if re.search(rf"</{html_tag}[ \t]*>", rest, flags=re.IGNORECASE):
                    leaf_kind = None
                    leaf_depth = 0
                    html_tag = None
                    prev_link_ref_depth = None
                out.append("")
                continue
            leaf_kind = None
            leaf_depth = 0
            html_tag = None
            prev_link_ref_depth = None

        if leaf_kind == "html_seq":
            m_depth, rest = _parse_bq_prefix(line, max_depth=leaf_depth)
            if m_depth == leaf_depth:
                if html_close_seq is not None and html_close_seq in rest:
                    leaf_kind = None
                    leaf_depth = 0
                    html_close_seq = None
                    prev_link_ref_depth = None
                out.append("")
                continue
            leaf_kind = None
            leaf_depth = 0
            html_close_seq = None
            prev_link_ref_depth = None

        if in_comment and comment_depth is not None:
            m_depth, _rest = _parse_bq_prefix(line, max_depth=comment_depth)
            if m_depth < comment_depth:
                in_comment = False
                comment_depth = None
                leaf_kind = None
                leaf_depth = 0
                prev_link_ref_depth = None

        if not in_comment and in_code_span_ticks == 0 and leaf_kind == "indented_code":
            m_depth, rest = _parse_bq_prefix(line, max_depth=leaf_depth)
            if m_depth == leaf_depth and (rest.strip() == "" or _has_4_col_indent(rest)):
                prev_link_ref_depth = None
                out.append(line if keep_fences else "")
                continue
            leaf_kind = None
            leaf_depth = 0
            prev_link_ref_depth = None

        line_depth, inner = _parse_bq_prefix(line)

        if not in_comment and in_code_span_ticks == 0:
            if inner.strip() == "":
                leaf_kind = None
                leaf_depth = 0
                prev_link_ref_depth = None
                out.append(line if line_depth > 0 else "")
                continue

            if leaf_kind == "paragraph" and line_depth == leaf_depth and _SETEXT_UNDERLINE_RE.match(inner):
                leaf_kind = None
                leaf_depth = 0
                prev_link_ref_depth = None
                out.append(line)
                continue

            if (leaf_kind != "paragraph" or line_depth > leaf_depth) and _has_4_col_indent(inner):
                leaf_kind = "indented_code"
                leaf_depth = line_depth
                prev_link_ref_depth = None
                out.append(line if keep_fences else "")
                continue

            m_open = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", inner)
            if m_open:
                f_tok = m_open.group(1)
                f_rest = m_open.group(2)
                if not (f_tok[0] == "`" and "`" in f_rest):
                    leaf_kind = "fence"
                    leaf_depth = line_depth
                    fence_char = f_tok[0]
                    fence_len = len(f_tok)
                    prev_link_ref_depth = None
                    out.append(line if keep_fences else "")
                    continue

            m_html1 = _HTML1_OPEN_RE.match(inner)
            if m_html1:
                tag = m_html1.group(1).lower()
                prev_link_ref_depth = None
                if not re.search(rf"</{tag}[ \t]*>", inner[m_html1.end():], flags=re.IGNORECASE):
                    leaf_kind = "html1"
                    leaf_depth = line_depth
                    html_tag = tag
                else:
                    leaf_kind = None
                    leaf_depth = 0
                    html_tag = None
                out.append("")
                continue

            m_html_seq = None
            close_seq = ""
            for rx, cseq in (
                (_HTML3_OPEN_RE, "?>"),
                (_HTML4_OPEN_RE, ">"),
                (_HTML5_OPEN_RE, "]]>"),
            ):
                m_try = rx.match(inner)
                if m_try:
                    m_html_seq = m_try
                    close_seq = cseq
                    break
            if m_html_seq is not None:
                prev_link_ref_depth = None
                if close_seq not in inner[m_html_seq.end():]:
                    leaf_kind = "html_seq"
                    leaf_depth = line_depth
                    html_close_seq = close_seq
                else:
                    leaf_kind = None
                    leaf_depth = 0
                    html_close_seq = None
                out.append("")
                continue

        was_in_comment = in_comment
        started_block_comment = (
            (not was_in_comment)
            and (in_code_span_ticks == 0)
            and bool(re.match(r"^ {0,3}<!--", inner))
        )
        buf: list[str] = []
        n = len(line)
        pos = 0
        while pos < n:
            if in_comment:
                close_idx = line.find("-->", pos)
                seg = line[pos:] if close_idx == -1 else line[pos:close_idx]
                if fail_on_comment_fence_ambiguity and ("```" in seg or "~~~" in seg):
                    raise _MarkdownCommentFenceAmbiguityError(
                        f"line {line_idx + 1} contains code fence delimiter inside multi-line HTML comment"
                    )
                if close_idx == -1:
                    break
                in_comment = False
                pos = close_idx + 3
                continue

            if in_code_span_ticks > 0:
                search_pos = pos
                close_start = -1
                while search_pos < n:
                    idx = line.find("`", search_pos)
                    if idx == -1:
                        break
                    c_end = idx
                    while c_end < n and line[c_end] == "`":
                        c_end += 1
                    if c_end - idx == in_code_span_ticks:
                        close_start = idx
                        break
                    search_pos = c_end
                if close_start != -1:
                    buf.append(line[pos : close_start + in_code_span_ticks])
                    pos = close_start + in_code_span_ticks
                    in_code_span_ticks = 0
                else:
                    buf.append(line[pos:])
                    pos = n
                continue

            ch = line[pos]
            if ch == "`":
                bs = 0
                k = pos - 1
                while k >= 0 and line[k] == "\\":
                    bs += 1
                    k -= 1
                if bs % 2 == 1:
                    buf.append(ch)
                    pos += 1
                    continue

                run_end = pos
                while run_end < n and line[run_end] == "`":
                    run_end += 1
                tick_len = run_end - pos
                search_pos = run_end
                close_start = -1
                while search_pos < n:
                    idx = line.find("`", search_pos)
                    if idx == -1:
                        break
                    c_end = idx
                    while c_end < n and line[c_end] == "`":
                        c_end += 1
                    if c_end - idx == tick_len:
                        close_start = idx
                        break
                    search_pos = c_end
                if close_start != -1:
                    buf.append(line[pos : close_start + tick_len])
                    pos = close_start + tick_len
                else:
                    buf.append(line[pos:run_end])
                    pos = run_end
                    if not (_ATX_HEADING_RE.match(inner) or _THEMATIC_BREAK_RE.match(inner)):
                        para_depth = (
                            leaf_depth
                            if (leaf_kind == "paragraph" and line_depth < leaf_depth)
                            else line_depth
                        )
                        if _has_closing_backticks_in_paragraph(lines, line_idx, tick_len, para_depth):
                            in_code_span_ticks = tick_len
                continue

            if line.startswith("<!--", pos):
                bs = 0
                k = pos - 1
                while k >= 0 and line[k] == "\\":
                    bs += 1
                    k -= 1
                if bs % 2 == 1:
                    buf.append(ch)
                    pos += 1
                    continue

                after = pos + 4
                if line.startswith(">", after):
                    pos = after + 1
                    continue
                if line.startswith("->", after):
                    pos = after + 2
                    continue
                close_idx = line.find("-->", after)
                if close_idx != -1:
                    pos = close_idx + 3
                else:
                    if fail_on_comment_fence_ambiguity and ("```" in line[after:] or "~~~" in line[after:]):
                        raise _MarkdownCommentFenceAmbiguityError(
                            f"line {line_idx + 1} contains code fence delimiter inside unclosed HTML comment"
                        )
                    in_comment = True
                    break
                continue

            buf.append(ch)
            pos += 1

        if in_comment:
            if not was_in_comment:
                comment_depth = line_depth if started_block_comment else None
        else:
            comment_depth = None

        visible_line = "".join(buf)
        out.append(visible_line)
        vis_depth, vis_inner = _parse_bq_prefix(visible_line)

        if in_comment:
            leaf_kind = None
            leaf_depth = 0
            prev_link_ref_depth = None
        elif started_block_comment:
            leaf_kind = None
            leaf_depth = 0
            prev_link_ref_depth = None
        elif in_code_span_ticks > 0:
            if not (leaf_kind == "paragraph" and vis_depth < leaf_depth):
                leaf_kind = "paragraph"
                leaf_depth = vis_depth
            prev_link_ref_depth = None
        elif vis_inner.strip() == "":
            if was_in_comment or not (leaf_kind == "paragraph" and vis_depth <= leaf_depth):
                leaf_kind = None
                leaf_depth = 0
            prev_link_ref_depth = None
        elif _ATX_HEADING_RE.match(vis_inner) or _THEMATIC_BREAK_RE.match(vis_inner):
            leaf_kind = None
            leaf_depth = 0
            prev_link_ref_depth = None
        elif (leaf_kind != "paragraph" or vis_depth > leaf_depth) and _EMPTY_LIST_ITEM_RE.match(vis_inner):
            leaf_kind = None
            leaf_depth = 0
            prev_link_ref_depth = None
        elif (leaf_kind != "paragraph" or vis_depth > leaf_depth) and _LINK_REF_DEF_RE.match(vis_inner):
            leaf_kind = None
            leaf_depth = 0
            prev_link_ref_depth = (
                None
                if re.search(r'[ \t]+(?:"[^"\n]*"|\'[^\'\n]*\'|\([^)\n]*\))[ \t]*$', vis_inner)
                else vis_depth
            )
        elif (
            prev_link_ref_depth is not None
            and vis_depth == prev_link_ref_depth
            and _LINK_REF_TITLE_ONLY_RE.match(vis_inner)
        ):
            leaf_kind = None
            leaf_depth = 0
            prev_link_ref_depth = None
        else:
            if not (leaf_kind == "paragraph" and vis_depth < leaf_depth):
                leaf_kind = "paragraph"
                leaf_depth = vis_depth
            prev_link_ref_depth = None

    return out


def _normalize_heading_title(raw_title: str) -> str:
    """Strip Markdown inline emphasis/code delimiters (*, _, `) around heading text."""
    text = raw_title.strip(" \t")
    for _ in range(4):
        unwrapped = re.sub(r"([*_`]+)(.+?)\1", r"\2", text)
        if unwrapped == text:
            break
        text = unwrapped
    return text.strip(" \t*_`")


def _parse_atx_heading(line: str) -> tuple[int, str] | None:
    """Parse a visible ATX heading (0-3 leading spaces, levels 1..6, plus legacy no-space ##/###进度回写)."""
    m = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|[ \t]*)$", line)
    if m:
        level = len(m.group(1))
        raw_title = (m.group(2) or "").strip(" \t")
        raw_title = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", raw_title).strip(" \t")
        return level, _normalize_heading_title(raw_title)
    m_ns = re.match(r"^ {0,3}(#{2,3})([*_`]*进度回写.*)$", line)
    if m_ns:
        level = len(m_ns.group(1))
        raw_title = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", m_ns.group(2).strip(" \t")).strip(" \t")
        return level, _normalize_heading_title(raw_title)
    return None


def _is_progress_heading_title(title: str) -> bool:
    """Return True iff normalized heading title names a `进度回写` section."""
    return bool(_PROGRESS_HEADING_TITLE_RE.match(title))


def _scan_visible_headings(visible_lines: list[str]) -> list[tuple[int, int, int, str]]:
    """Return all visible ATX & Setext headings as `(start_idx, end_idx, level, normalized_title)`."""
    headings: list[tuple[int, int, int, str]] = []
    para_start: int | None = None
    in_list = False
    for i, line in enumerate(visible_lines):
        if not line.strip():
            para_start = None
            in_list = False
            continue
        if para_start is not None and _SETEXT_UNDERLINE_RE.match(line):
            underline = line.lstrip(" ")
            level = 1 if underline.startswith("=") else 2
            raw_title = " ".join(visible_lines[k].strip() for k in range(para_start, i))
            headings.append((para_start, i, level, _normalize_heading_title(raw_title)))
            para_start = None
            in_list = False
            continue
        parsed = _parse_atx_heading(line)
        if parsed is not None:
            headings.append((i, i, parsed[0], parsed[1]))
            para_start = None
            in_list = False
            continue
        if (
            re.match(r"^ {0,3}>", line)
            or _THEMATIC_BREAK_RE.match(line)
        ):
            para_start = None
            in_list = False
            continue
        if (
            _EMPTY_LIST_ITEM_RE.match(line)
            or _NON_EMPTY_LIST_INTERRUPT_RE.match(line)
            or re.match(r"^ {0,3}\d{1,9}[.)][ \t]+", line)
        ):
            para_start = None
            in_list = True
            continue
        if para_start is None and (
            _has_4_col_indent(line)
            or _LINK_REF_DEF_RE.match(line)
            or (in_list and line.startswith(" "))
        ):
            continue
        if para_start is None:
            para_start = i
            in_list = False
    return headings


def _locate_unique_progress_section(
    visible_lines: list[str],
) -> tuple[str, list[str], int, int]:
    """Locate the unique visible `进度回写` section using unified heading/termination rules.

    Returns `(status_code, section_lines, heading_count, sec_level)` where `status_code` is one of
    `"ok"`, `"missing"`, `"duplicate"`, `"invalid_level"`.
    """
    headings = _scan_visible_headings(visible_lines)
    progress_hits = [
        (start_idx, end_idx, level, title)
        for (start_idx, end_idx, level, title) in headings
        if _is_progress_heading_title(title)
    ]
    if len(progress_hits) == 0:
        return "missing", [], 0, 0
    if len(progress_hits) > 1:
        return "duplicate", [], len(progress_hits), progress_hits[0][2]

    _sec_start_idx, sec_end_idx, sec_level, _title = progress_hits[0]
    if sec_level not in (2, 3):
        return "invalid_level", [], 1, sec_level

    body_end = len(visible_lines)
    for h_start, _h_end, h_level, _h_title in headings:
        if h_start > sec_end_idx and h_level <= sec_level:
            body_end = h_start
            break
    return "ok", visible_lines[sec_end_idx + 1 : body_end], 1, sec_level


def _strip_fences_and_comments(text: str) -> list[str]:
    """Strip fenced/indented code blocks, type-1 raw HTML blocks, and HTML comments (1:1 lines)."""
    return _lex_markdown_lines(text, keep_fences=False)


def parse_card_live_status(card_path: Path) -> tuple[str, bool, bool]:
    """Extract live top-level `- 状态：` inside the unique visible `##`/`### 进度回写` section (fail-closed).

    Returns `(status_raw, is_closed, parse_ok)`.
    """
    try:
        text = card_path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return "", False, False

    try:
        visible = _lex_markdown_lines(
            text,
            keep_fences=False,
            fail_on_comment_fence_ambiguity=True,
        )
    except _MarkdownCommentFenceAmbiguityError:
        return "", False, False

    status_code, section_lines, _heading_count, _sec_level = _locate_unique_progress_section(visible)
    if status_code != "ok":
        return "", False, False

    status_vals: list[str] = []
    for line in section_lines:
        m_st = re.match(r"^-[ \t]+\**状态\**[ \t]*[：:]\**[ \t]*(.*)$", line)
        if m_st:
            status_vals.append(m_st.group(1).strip(" \t`*"))

    # Require unique visible 进度回写 section and unique non-empty top-level status line
    if len(status_vals) != 1 or not status_vals[0]:
        return "", False, False

    raw_status = status_vals[0]
    exact_closed = bool(EXACT_CLOSED_STATUS_RE.match(raw_status))
    has_open = any(tok in raw_status for tok in OPEN_CARD_MARKERS)
    has_negation = any(tok in raw_status for tok in CLOSED_NEGATION_TOKENS)
    has_closed_marker = any(tok in raw_status for tok in ("✅", "已收口", "🗄", "作废"))
    # Fail-closed: closed ONLY on exact terminal status (`✅已收口` or `🗄️作废`) with no open/negation tokens
    is_closed = bool(exact_closed and not has_open and not has_negation)
    is_clean_open = bool(has_open and not has_closed_marker)
    parse_ok = bool(is_closed or is_clean_open)
    return raw_status, is_closed, parse_ok


def scan_workspace_cards(ws: Path) -> dict[str, CardStatusInfo]:
    """Scan active cards_dir and archived_cards_dir in <ws> for live card statuses."""
    cards_dir_rel = "文档/任务卡"
    archived_dir_rel: str | None = None
    fallback_dirs = ["任务卡"]

    hc_path = ws / "handoff_config.json"
    if hc_path.is_file():
        try:
            hc = json.loads(hc_path.read_bytes().decode("utf-8-sig"))
            if isinstance(hc, dict):
                if isinstance(hc.get("cards_dir"), str) and hc["cards_dir"].strip():
                    cards_dir_rel = hc["cards_dir"].strip().replace("\\", "/").strip("/")
                elif isinstance(hc.get("docs_dir"), str) and hc["docs_dir"].strip():
                    docs_rel = hc["docs_dir"].strip().replace("\\", "/").strip("/")
                    cards_dir_rel = f"{docs_rel}/任务卡"
                if isinstance(hc.get("archived_cards_dir"), str) and hc["archived_cards_dir"].strip():
                    archived_dir_rel = hc["archived_cards_dir"].strip().replace("\\", "/").strip("/")
        except Exception:
            pass

    if not archived_dir_rel:
        archived_dir_rel = f"{cards_dir_rel}/_归档"

    card_map: dict[str, CardStatusInfo] = {}
    search_specs: list[tuple[Path, bool]] = [(ws / cards_dir_rel, False)]
    for fb in fallback_dirs:
        p_fb = ws / fb
        if p_fb != ws / cards_dir_rel:
            search_specs.append((p_fb, False))
    search_specs.append((ws / archived_dir_rel, True))

    seen_files: set[str] = set()
    for folder, is_archived in search_specs:
        if not folder.is_dir():
            continue
        for md in sorted(folder.glob("*.md")):
            if not md.is_file():
                continue
            if md.name == ARCHIVED_INDEX_FILENAME or "复核" in md.stem:
                continue
            canon_f = norm_canonical(md)
            if canon_f in seen_files:
                continue
            seen_files.add(canon_f)
            cid = _extract_card_id_from_stem(md.stem)
            if not cid:
                continue
            status_raw, is_closed, parse_ok = parse_card_live_status(md)
            ck = cid.casefold()
            if ck not in card_map:
                card_map[ck] = CardStatusInfo(
                    card_id=cid,
                    path=str(md),
                    status_raw=status_raw,
                    is_closed=is_closed,
                    archived=is_archived,
                    parse_ok=parse_ok,
                )
            else:
                # Duplicate card files for the same card ID are ambiguous -> fail-closed protect
                prev = card_map[ck]
                card_map[ck] = CardStatusInfo(
                    card_id=prev.card_id,
                    path=f"{prev.path}; {md}",
                    status_raw="AMBIGUOUS_DUPLICATE_CARD",
                    is_closed=False,
                    archived=prev.archived and is_archived,
                    parse_ok=False,
                )
    return card_map


_LEDGER_WORKSPACE_FIELDS: tuple[str, ...] = (
    "workspace_canonical",
    "workspace",
    "workspace_display",
    "workdir",
    "cwd",
)
_LEDGER_STR_FIELDS: tuple[str, ...] = (
    "workspace",
    "workspace_canonical",
    "workspace_display",
    "workdir",
    "cwd",
    "sessionKey",
    "session_key",
    "client_ref",
    "clientRef",
    "card_id",
    "card",
    "status",
)


def _record_matches_workspace(
    rec: dict[str, Any],
    ws_canon_norm: str,
    norm_cache: dict[str, str | None] | None = None,
) -> bool:
    ws_is_unc = ws_canon_norm.startswith("\\\\") or ws_canon_norm.startswith("//")
    for key in _LEDGER_WORKSPACE_FIELDS:
        val = rec.get(key)
        if isinstance(val, str) and val.strip():
            raw = val.strip()
            if "\x00" in raw:
                continue
            # Fast-path: on Windows, a UNC path never resolves to a local drive-letter canonical path
            if os.name == "nt" and not ws_is_unc and (raw.startswith("\\\\") or raw.startswith("//")):
                continue
            # Fast-path exact string match avoids redundant filesystem/network resolve
            if os.path.normcase(os.path.normpath(raw)) == ws_canon_norm:
                return True
            if norm_cache is not None and raw in norm_cache:
                resolved = norm_cache[raw]
            else:
                try:
                    resolved = norm_canonical(raw)
                except (OSError, ValueError):
                    resolved = None
                if norm_cache is not None:
                    norm_cache[raw] = resolved
            if resolved == ws_canon_norm:
                return True
    return False


def _first_nonempty_str(obj: dict[str, Any], *keys: str) -> str | None:
    for k in keys:
        val = obj.get(k)
        if isinstance(val, str) and val.strip():
            return val
    return None


def _validate_ledger_fields(obj: dict[str, Any], label: str) -> str | None:
    """Fail-closed type & NUL-byte check on every present workspace/binding/identity/status key."""
    for field in _LEDGER_STR_FIELDS:
        if field in obj:
            val = obj[field]
            if val is not None and not isinstance(val, str):
                return f"ledger record {label}.{field} must be string or null, got {type(val).__name__}"
            if isinstance(val, str) and "\x00" in val:
                return f"ledger record {label}.{field} contains embedded NUL byte"
    return None


def _extract_ledger_records_dict(data: Any, kind: str) -> tuple[list[tuple[str, dict[str, Any]]], str | None]:
    """Validate ALL present known ledger containers fail-closed and extract merged `(fp, record)` tuples.

    Requires at least one expected container key (`records`/`dispatches` for dispatch,
    `triggered`/`records` for review), strictly validates EVERY present key across the
    three-container union `("triggered", "records", "dispatches")` as a JSON object (`dict`),
    validates EVERY record, EVERY `history[]` item, and EVERY present workspace/binding/identity/
    status field type BEFORE any workspace filtering, and merges records across all present containers.
    """
    if not isinstance(data, dict):
        return [], f"top-level JSON must be an object, got {type(data).__name__}"

    expected_keys = ("records", "dispatches") if kind == "dispatch" else ("triggered", "records")
    if not any(k in data for k in expected_keys):
        return [], f"missing expected {kind} ledger container key ({'/'.join(expected_keys)})"

    all_known_keys = ("triggered", "records", "dispatches")
    present_keys = [k for k in all_known_keys if k in data]

    items: list[tuple[str, dict[str, Any]]] = []
    for container_key in present_keys:
        container = data[container_key]
        if not isinstance(container, dict):
            return [], f"ledger container {container_key!r} must be a JSON object (dict), got {type(container).__name__}"

        for fp, rec in container.items():
            fp_str = str(fp)
            rec_label = f"{container_key}[{fp!r}]"
            if not isinstance(rec, dict):
                return [], f"ledger record {rec_label} must be an object, got {type(rec).__name__}"
            field_err = _validate_ledger_fields(rec, rec_label)
            if field_err is not None:
                return [], field_err
            hist = rec.get("history")
            if hist is not None:
                if not isinstance(hist, list):
                    return [], f"ledger record {rec_label}.history must be a list of objects"
                for h_idx, h_item in enumerate(hist):
                    if not isinstance(h_item, dict):
                        return [], (
                            f"ledger record {rec_label}.history[{h_idx}] must be an object, "
                            f"got {type(h_item).__name__}"
                        )
                    h_err = _validate_ledger_fields(h_item, f"{rec_label}.history[{h_idx}]")
                    if h_err is not None:
                        return [], h_err
            items.append((fp_str, rec))
    return items, None


def load_workspace_ledgers(
    ws_canon_norm: str,
    state_dir: Path,
    dispatch_override: str | None,
    review_override: str | None,
    *,
    norm_cache: dict[str, str | None] | None = None,
) -> tuple[dict[str, list[LedgerEntry]], dict[str, list[LedgerEntry]], list[str], list[dict[str, Any]]]:
    """Load dispatch & review ledgers scoped strictly to this workspace (fail-closed on corruption).

    Returns `(by_session_key, by_client_ref, loaded_paths, ledger_errors)`.
    """
    dispatch_paths: list[Path] = []
    if dispatch_override:
        dispatch_paths.append(Path(dispatch_override).expanduser())
    else:
        for name in ("executor-dispatcher-state.json", "dispatch-ledger.json"):
            cand = state_dir / name
            if cand.exists():
                dispatch_paths.append(cand)

    review_paths: list[Path] = []
    if review_override:
        review_paths.append(Path(review_override).expanduser())
    else:
        for name in ("review-dispatcher-state.json", "review-triggers.json"):
            cand = state_dir / name
            if cand.exists():
                review_paths.append(cand)

    by_skey: dict[str, list[LedgerEntry]] = {}
    by_cref: dict[str, list[LedgerEntry]] = {}
    if norm_cache is None:
        norm_cache = {}
    loaded_paths: list[str] = []
    ledger_errors: list[dict[str, Any]] = []

    def _record_corrupt(path: Path, kind: str, error_msg: str) -> None:
        ledger_errors.append({
            "stage": "load_ledgers",
            "kind": kind,
            "path": str(path),
            "reason": "ledger_corrupted",
            "error": error_msg,
        })

    def _register(entry: LedgerEntry) -> None:
        if entry.session_key:
            lst = by_skey.setdefault(entry.session_key, [])
            if entry not in lst:
                lst.append(entry)
        if entry.client_ref:
            lst = by_cref.setdefault(entry.client_ref, [])
            if entry not in lst:
                lst.append(entry)

    def _ingest_file(path: Path, kind: str) -> None:
        if not path.exists():
            return
        if not path.is_file():
            _record_corrupt(path, kind, f"expected regular file for {kind} ledger, found non-file path")
            return
        try:
            raw_bytes = path.read_bytes()
            data = json.loads(
                raw_bytes.decode("utf-8-sig"),
                object_pairs_hook=_strict_no_duplicate_keys,
                parse_constant=_reject_nonfinite_json,
                parse_float=_parse_finite_float,
            )
        except Exception as exc:
            _record_corrupt(path, kind, f"{type(exc).__name__}: {exc}")
            return

        records, struct_err = _extract_ledger_records_dict(data, kind)
        if struct_err is not None:
            _record_corrupt(path, kind, struct_err)
            return

        loaded_paths.append(str(path))
        for fp, rec in records:
            if not _record_matches_workspace(rec, ws_canon_norm, norm_cache):
                continue
            card_id_raw = rec.get("card_id") or rec.get("card")
            card_id = str(card_id_raw).strip() if isinstance(card_id_raw, str) and card_id_raw.strip() else None
            status = str(rec.get("status") or "").strip().lower() or "success"
            skey = _first_nonempty_str(rec, "sessionKey", "session_key")
            cref = _first_nonempty_str(rec, "client_ref", "clientRef")
            _register(LedgerEntry(
                kind=kind,
                fp=fp,
                card_id=card_id,
                status=status,
                session_key=skey,
                client_ref=cref,
                from_history=False,
            ))

            # Also inspect prior attempts in `history` so superseded/voided/failed sessions are tracked.
            # Historical snapshots NEVER carry live `pending`/`success` status: keep obsolete statuses
            # verbatim and coerce any prior active status (`success`/`pending`/other) to `superseded`.
            # Historical entries MUST NEVER inherit parent `card_id`: if a history entry lacks its own
            # `card_id`/`card`, keep `card_id=None` so Guardrail 3 protects it as `unconfirmable_card_status`.
            hist = rec.get("history")
            if isinstance(hist, list):
                for h_item in hist:
                    h_card_raw = h_item.get("card_id") or h_item.get("card")
                    h_card = str(h_card_raw).strip() if isinstance(h_card_raw, str) and h_card_raw.strip() else None
                    raw_h_status = str(h_item.get("status") or "").strip().lower()
                    h_status = raw_h_status if raw_h_status in OBSOLETE_LEDGER_STATUSES else "superseded"
                    h_skey = _first_nonempty_str(h_item, "sessionKey", "session_key")
                    h_cref = _first_nonempty_str(h_item, "client_ref", "clientRef")
                    if h_skey or h_cref:
                        _register(LedgerEntry(
                            kind=kind,
                            fp=fp,
                            card_id=h_card,
                            status=h_status,
                            session_key=h_skey,
                            client_ref=h_cref,
                            from_history=True,
                        ))

    for p in dispatch_paths:
        _ingest_file(p, "dispatch")
    for p in review_paths:
        _ingest_file(p, "review")

    return by_skey, by_cref, loaded_paths, ledger_errors


def _extract_quoted_refs(sess: dict[str, Any]) -> list[str]:
    """Detect any `[dispatch_ref:...]` / `[review_ref:...]` quotations in preview/title text."""
    haystack = "\n".join(
        sess[k] for k in ("preview", "title") if isinstance(sess.get(k), str) and sess[k]
    )
    quoted: list[str] = []
    for rx in (DISPATCH_REF_RE, REVIEW_REF_RE):
        for m in rx.finditer(haystack):
            ref_tok = m.group(1).strip()
            if ref_tok and ref_tok not in quoted:
                quoted.append(ref_tok)
    return quoted


def match_session_to_ledger(
    sess: dict[str, Any],
    by_skey: dict[str, list[LedgerEntry]],
    by_cref: dict[str, list[LedgerEntry]],
) -> list[LedgerEntry]:
    """Resolve confirmed ledger ownership for a live session (fail-closed).

    - An entry with an explicit non-empty `sessionKey` matches ONLY that exact `sessionKey`.
    - Structured exact `clientRef` (non-empty string without leading/trailing whitespace)
      matches entries whose `sessionKey` matches or is unset (provided no ledger entry for
      that `clientRef` binds a conflicting `sessionKey`).
    - Preview/title `[dispatch_ref:...]`/`[review_ref:...]` text quotations NEVER establish
      confirmed ownership for deletion.
    """
    matched: list[LedgerEntry] = []

    def _add(entry: LedgerEntry) -> None:
        if entry not in matched:
            matched.append(entry)

    raw_skey = sess.get("sessionKey")
    skey, skey_err = _validate_session_key(raw_skey)
    if skey_err is not None or skey is None:
        return matched
    if skey in by_skey:
        for e in by_skey[skey]:
            _add(e)

    raw_cref = sess.get("clientRef")
    if isinstance(raw_cref, str) and raw_cref and raw_cref == raw_cref.strip():
        if raw_cref in by_cref:
            entries = by_cref[raw_cref]
            has_conflicting_skey = any(
                e.session_key is not None and e.session_key != skey for e in entries
            )
            for e in entries:
                if e.session_key == skey:
                    _add(e)
                elif e.session_key is None and not has_conflicting_skey:
                    _add(e)

    return matched


def parse_card_filters(raw_cards: list[str] | None) -> list[str]:
    """Parse explicit `--card` filters; fail-closed if any explicit `--card` argument is blank/empty."""
    if raw_cards is None or len(raw_cards) == 0:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_cards:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"--card 参数不能为空或纯空白：{item!r}")
        item_tokens: list[str] = []
        for part in item.split(","):
            tok = part.strip()
            if tok:
                item_tokens.append(tok)
        if not item_tokens:
            raise ValueError(f"--card 参数未包含有效卡号：{item!r}")
        for tok in item_tokens:
            if tok.casefold() not in seen:
                seen.add(tok.casefold())
                out.append(tok)
    if not out:
        raise ValueError("--card 参数未解析出任何有效卡号。")
    return out


def _extract_spawned_from_info(item: dict[str, Any]) -> tuple[str, list[str], str | None]:
    """Extract parent sessionKey from top-level `spawnedFrom` and/or nested `spawned.from`.

    Returns `(resolved_parent, all_referenced_parents, conflict_detail)`.
    Fail-closed on:
      - conflicting non-empty `spawnedFrom` vs `spawned.from` (protects both parents),
      - malformed non-string/non-null `spawnedFrom`,
      - malformed non-dict/non-null `spawned`,
      - malformed non-string/non-null `spawned.from`.
    In all malformed/conflict cases, any valid parent reference on the other side is still
    returned in `all_referenced_parents` so parent protection remains intact.
    """
    raw_top = item.get("spawnedFrom")
    malformed_parts: list[str] = []
    if raw_top is None:
        top_s = ""
    elif isinstance(raw_top, str):
        top_s = raw_top.strip()
    else:
        top_s = ""
        malformed_parts.append(f"spawnedFrom={raw_top!r} ({type(raw_top).__name__})")

    sp_obj = item.get("spawned")
    if sp_obj is None:
        nest_s = ""
    elif isinstance(sp_obj, dict):
        raw_nested = sp_obj.get("from")
        if raw_nested is None:
            nest_s = ""
        elif isinstance(raw_nested, str):
            nest_s = raw_nested.strip()
        else:
            nest_s = ""
            malformed_parts.append(f"spawned.from={raw_nested!r} ({type(raw_nested).__name__})")
    else:
        nest_s = ""
        malformed_parts.append(f"spawned={sp_obj!r} ({type(sp_obj).__name__})")

    refs: list[str] = []
    if top_s:
        refs.append(top_s)
    if nest_s and nest_s not in refs:
        refs.append(nest_s)

    if malformed_parts:
        return (
            "",
            refs,
            f"malformed parent reference field(s): {', '.join(malformed_parts)} (fail-closed)",
        )

    if top_s and nest_s and top_s != nest_s:
        return (
            "",
            refs,
            f"conflicting parent references: spawnedFrom={top_s!r} != spawned.from={nest_s!r} (fail-closed)",
        )
    return (top_s or nest_s), refs, None


def check_terminal_state(sess: dict[str, Any]) -> tuple[bool, str, str]:
    """Guardrail 2: fail-closed terminal state validation."""
    running_raw = sess.get("running")
    if running_raw is not None and running_raw is not False:
        return (
            False,
            "active_session",
            f"session has running={running_raw!r} (expected False or omitted; fail-closed)",
        )
    streaming_raw = sess.get("streaming")
    if streaming_raw is not None and streaming_raw is not False:
        return (
            False,
            "active_session",
            f"session has streaming={streaming_raw!r} (expected False or omitted; fail-closed)",
        )
    settled_raw = sess.get("settled")
    if settled_raw is not None and settled_raw is not True:
        return (
            False,
            "unsettled_session",
            f"session has settled={settled_raw!r} (expected True or omitted; fail-closed)",
        )

    for inter_key in ("interactions", "pendingInteractions"):
        val = sess.get(inter_key)
        if val:
            return False, "pending_interactions", f"session has non-empty {inter_key}"

    run_state_raw = sess.get("runState")
    run_state = ""
    if run_state_raw is not None:
        if not isinstance(run_state_raw, str):
            return (
                False,
                "non_terminal_run_state",
                f"session runState={run_state_raw!r} is non-string (fail-closed)",
            )
        run_state = run_state_raw.strip().lower()
        if run_state:
            if (
                run_state in ACTIVE_RUN_STATES
                or "running" in run_state
                or "stream" in run_state
                or "active" in run_state
            ):
                return False, "active_run_state", f"session runState={run_state!r} indicates active execution"
            if run_state not in TERMINAL_PHASES:
                return (
                    False,
                    "non_terminal_run_state",
                    f"session runState={run_state_raw!r} is not in allowed terminal states {sorted(TERMINAL_PHASES)}",
                )

    phase_raw = sess.get("phase")
    if phase_raw is not None:
        phase = phase_raw.strip().lower() if isinstance(phase_raw, str) else ""
        if phase not in TERMINAL_PHASES:
            return (
                False,
                "non_terminal_phase",
                f"session phase={phase_raw!r} is not in allowed terminal phases {sorted(TERMINAL_PHASES)}",
            )
        detail = f"phase={phase}, runState={run_state}" if run_state else f"phase={phase}"
        return True, "terminal", detail

    # Modern Mirasim `sessions --full` omits `phase` for finished sessions while reporting terminal `runState`
    if run_state in TERMINAL_PHASES:
        return True, "terminal", f"runState={run_state}"

    return (
        False,
        "non_terminal_phase",
        f"session phase=None and runState={run_state_raw!r} are not in allowed terminal phases {sorted(TERMINAL_PHASES)}",
    )


def evaluate_usefulness(
    matched_entries: list[LedgerEntry],
    card_map: dict[str, CardStatusInfo],
    cards_filter: list[str],
    *,
    quoted_refs: list[str] | None = None,
) -> tuple[bool, str, str, str | None]:
    """Guardrail 3: fail-closed 'definitely useless' check.

    `--card` ONLY narrows scope and NEVER bypasses open-card, pending-ledger, or
    multi-card safety checks. Every linked record (including obsolete/history records)
    must carry a valid `card_id` pointing to a uniquely parsed workspace card, and every
    live non-obsolete record must belong to a confirmed closed/voided card before a
    session may become a candidate.

    Returns (eligible, reason_code, detail, primary_card_id).
    """
    cards_filter_cf = {c.casefold() for c in cards_filter}
    entry_cards: list[str] = []
    for e in matched_entries:
        if e.card_id and e.card_id.casefold() not in {c.casefold() for c in entry_cards}:
            entry_cards.append(e.card_id)
    primary_card = entry_cards[0] if entry_cards else None

    if not matched_entries:
        if quoted_refs:
            return (
                False,
                "quoted_ref_only",
                f"session only quotes ref(s) {quoted_refs} in preview/title without confirmed sessionKey/clientRef ledger ownership (requires manual verification)",
                None,
            )
        if cards_filter_cf:
            return False, "card_filter_mismatch", "session is not linked to any requested --card in workspace ledger", None
        return False, "unlinked_session", "session has no workspace ledger record (fail-closed protection)", None

    # Scope narrowing ONLY: if --card is specified, session must match at least one requested card
    matching_cards: list[str] = []
    if cards_filter_cf:
        matching_cards = [c for c in entry_cards if c.casefold() in cards_filter_cf]
        if not matching_cards:
            return (
                False,
                "card_filter_mismatch",
                f"session belongs to card(s) {entry_cards}, not in --card filter {cards_filter}",
                primary_card,
            )

    resolved_primary = matching_cards[0] if matching_cards else primary_card

    # Never touch any session with a live (non-history) pending ledger lock/record
    if any((not e.from_history) and e.status == "pending" for e in matched_entries):
        return False, "ledger_pending", "session has an active pending ledger record", resolved_primary

    # Evaluate EVERY associated record and EVERY associated card (fail-closed across multi-card bindings)
    open_active_cards: list[str] = []
    unconfirmable_obsolete: list[str] = []
    closed_cards: list[str] = []
    for e in matched_entries:
        cid = e.card_id
        cinfo = card_map.get(cid.casefold()) if cid else None
        if e.from_history or e.status in OBSOLETE_LEDGER_STATUSES:
            if not cid:
                label = f"missing_card_id(status={e.status}, fp={e.fp})"
                if label not in unconfirmable_obsolete:
                    unconfirmable_obsolete.append(label)
                continue
            if cinfo is None:
                label = f"{cid}(card_not_found)"
                if label not in unconfirmable_obsolete:
                    unconfirmable_obsolete.append(label)
                continue
            if not cinfo.parse_ok:
                label = f"{cid}({cinfo.status_raw or 'unparseable_card_status'})"
                if label not in unconfirmable_obsolete:
                    unconfirmable_obsolete.append(label)
                continue
            if cinfo.is_closed and cid not in closed_cards:
                closed_cards.append(cid)
            continue
        # Live non-obsolete record (e.g. `success` or any unrecognized non-obsolete status)
        if cinfo is not None and cinfo.parse_ok and cinfo.is_closed:
            if cid and cid not in closed_cards:
                closed_cards.append(cid)
            continue
        status_label = cinfo.status_raw if (cinfo and cinfo.status_raw) else "unconfirmable_card_status"
        label = f"{cid or 'unknown'}({status_label})"
        if label not in open_active_cards:
            open_active_cards.append(label)

    if open_active_cards:
        return (
            False,
            "open_card_active_session",
            f"session is active on non-closed/unconfirmable card(s): {', '.join(open_active_cards)}",
            resolved_primary,
        )

    if unconfirmable_obsolete:
        return (
            False,
            "unconfirmable_card_status",
            f"obsolete ledger record(s) lack confirmable workspace card status: {', '.join(unconfirmable_obsolete)}",
            resolved_primary,
        )

    if all(e.from_history or e.status in OBSOLETE_LEDGER_STATUSES for e in matched_entries):
        ob_statuses = sorted({e.status for e in matched_entries})
        return (
            True,
            "obsolete_ledger_record",
            f"all ledger records obsolete ({', '.join(ob_statuses)})",
            resolved_primary,
        )

    if closed_cards and all(
        (
            (not e.from_history)
            and e.status != "pending"
            and e.card_id is not None
            and e.card_id.casefold() in card_map
            and card_map[e.card_id.casefold()].parse_ok
            and card_map[e.card_id.casefold()].is_closed
        )
        or (
            (e.from_history or e.status in OBSOLETE_LEDGER_STATUSES)
            and e.card_id is not None
            and e.card_id.casefold() in card_map
            and card_map[e.card_id.casefold()].parse_ok
        )
        for e in matched_entries
    ):
        statuses_desc = ", ".join(
            f"{cid}:{card_map[cid.casefold()].status_raw}" for cid in closed_cards if cid.casefold() in card_map
        )
        out_card = matching_cards[0] if matching_cards else closed_cards[0]
        return True, "card_closed", f"associated card(s) closed ({statuses_desc})", out_card

    return False, "unclassified_protected", "session does not satisfy closed-card or obsolete-ledger criteria", resolved_primary


def _session_item_worktree_evidence(sess: dict[str, Any]) -> str | None:
    """Detect any worktree evidence directly present on a session listing item."""
    for key in ("worktreePath", "worktree_path"):
        if key in sess:
            val = sess[key]
            if val is not None and val != "":
                return f"session listing item indicates {key}={val!r}"
    for key in ("worktree", "hasWorktree", "worktreeBranch"):
        if key in sess:
            val = sess[key]
            if val is None or val is False or val == "":
                continue
            if isinstance(val, bool) and val is True:
                return f"session listing item indicates {key}=True"
            if isinstance(val, str) and val != "":
                return f"session listing item indicates {key}={val!r}"
            if bool(val):
                return f"session listing item indicates {key}={val!r}"
    return None


def _collect_current_sessions(cli_values: list[str] | None) -> set[str]:
    """Collect protected current-session keys from BOTH env vars AND --current-session CLI args."""
    keys: set[str] = set()
    for env_name in CURRENT_SESSION_ENV_VARS:
        val = os.environ.get(env_name, "").strip()
        if val:
            keys.add(val)
    if cli_values:
        for item in cli_values:
            if isinstance(item, str) and item.strip():
                keys.add(item.strip())
    return keys


def _infer_argv_meta(raw_argv: list[str]) -> tuple[str, str, bool, str | None, str | None]:
    mode = "apply" if "--apply" in raw_argv else "dry-run"
    action = "delete"
    purge_native = "--purge-native" in raw_argv
    workspace: str | None = None
    source: str | None = "all"
    for i, tok in enumerate(raw_argv):
        if tok == "--action" and i + 1 < len(raw_argv):
            cand = raw_argv[i + 1].strip()
            if cand in ("delete", "archive"):
                action = cand
        elif tok.startswith("--action="):
            cand = tok.split("=", 1)[1].strip()
            if cand in ("delete", "archive"):
                action = cand
        elif tok == "--workspace" and i + 1 < len(raw_argv):
            workspace = raw_argv[i + 1]
        elif tok.startswith("--workspace="):
            workspace = tok.split("=", 1)[1]
        elif tok == "--source":
            if i + 1 < len(raw_argv) and raw_argv[i + 1].strip() in VALID_SESSION_SOURCES:
                source = raw_argv[i + 1].strip()
            else:
                source = None
        elif tok.startswith("--source="):
            cand_s = tok.split("=", 1)[1].strip()
            source = cand_s if cand_s in VALID_SESSION_SOURCES else None
    return mode, action, purge_native, workspace, source


def _emit_audit_error(
    *,
    mode: str,
    action: str,
    purge_native: bool,
    workspace: str | None,
    workspace_canonical: str | None,
    stage: str,
    detail: str,
    returncode: int,
    reason: str | None = None,
    host_returncode: int | None = None,
    source: str | None = None,
) -> int:
    err_entry: dict[str, Any] = {"stage": stage, "returncode": returncode, "detail": detail}
    if reason:
        err_entry["reason"] = reason
    if host_returncode is not None:
        err_entry["host_returncode"] = host_returncode
    err_payload: dict[str, Any] = {
        "ok": False,
        "mode": mode,
        "action": action,
        "purge_native": bool(purge_native),
        "source": source,
        "workspace": workspace,
        "workspace_canonical": workspace_canonical,
        "summary": {"scanned": 0, "candidates": 0, "executed": 0, "protected": 0, "errors": 1},
        "candidates": [],
        "executed": [],
        "protected": [],
        "errors": [err_entry],
    }
    print(json.dumps(err_payload, ensure_ascii=False, indent=2, allow_nan=False))
    return returncode if returncode != 0 else 1


def build_parser() -> AuditArgumentParser:
    p = AuditArgumentParser(
        description="Workspace-scoped Mirasim child-session lifecycle manager with 5 fail-closed guardrails.",
        allow_abbrev=False,
    )
    p.add_argument("--workspace", required=True, help="Target workspace directory (REQUIRED, single-workspace scope)")

    mode_grp = p.add_mutually_exclusive_group()
    mode_grp.add_argument("--dry-run", action="store_true", help="Preview candidates & protections without mutating (default)")
    mode_grp.add_argument("--apply", action="store_true", help="Execute delete/archive on verified candidates")

    p.add_argument(
        "--action",
        choices=("delete", "archive"),
        default="delete",
        help="Cleanup action (default: delete -> ui-cli session delete; archive -> ui-cli session archive)",
    )
    p.add_argument(
        "--purge-native",
        action="store_true",
        default=False,
        help="Forward --purge-native to `session delete` (only valid with --action delete)",
    )
    p.add_argument(
        "--card",
        action="append",
        default=None,
        help="Optional card ID scope filter (repeatable or comma-separated; narrows scope only, never bypasses open-card protection)",
    )
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="Mirasim UI CLI port (default 4970)")
    p.add_argument(
        "--mirasim-bin",
        "--mirasim-cmd",
        dest="mirasim_bin",
        default=None,
        help="Optional path to Mirasim CLI executable or mock script",
    )
    p.add_argument("--state-dir", default=None, help="State directory containing ledgers (default ~/.mirasim)")
    p.add_argument("--dispatch-ledger", default=None, help="Explicit path to dispatch ledger JSON")
    p.add_argument("--review-ledger", default=None, help="Explicit path to review ledger JSON")
    p.add_argument(
        "--current-session",
        action="append",
        default=None,
        help="Explicit current sessionKey to protect from self-deletion (repeatable; combined with MIRASIM_SESSION_KEY)",
    )
    p.add_argument(
        "--expand-unc",
        action="store_true",
        default=False,
        help="Expand mapped drive paths to UNC for --cwd (default False: preserve X:\\...)",
    )
    p.add_argument(
        "--timeout",
        type=int,
        default=CLI_TIMEOUT_SEC,
        help=f"Per-session CLI timeout in seconds for delete-info/delete/archive (default {CLI_TIMEOUT_SEC}, range {MIN_TIMEOUT_SEC}-{MAX_TIMEOUT_SEC})",
    )
    p.add_argument(
        "--list-timeout",
        type=int,
        default=None,
        help=f"Timeout in seconds for `sessions --full` listing (default max({LIST_SESSIONS_TIMEOUT_SEC}, --timeout), range {MIN_TIMEOUT_SEC}-{MAX_TIMEOUT_SEC})",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_DELETE_INFO_WORKERS,
        help=f"Concurrent worker threads for read-only `session delete-info` probes (default {DEFAULT_DELETE_INFO_WORKERS}, range 1-{MAX_DELETE_INFO_WORKERS})",
    )
    p.add_argument(
        "--source",
        choices=VALID_SESSION_SOURCES,
        default="all",
        help="Session listing source scope: 'all' (default, full cross-source parent visibility) or 'managed' (Mira-managed sessions only, skips agent-native transcript scan)",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    try:
        args = parser.parse_args(raw_argv)
    except _CliParseError as exc:
        mode_i, action_i, purge_i, ws_i, src_i = _infer_argv_meta(raw_argv)
        return _emit_audit_error(
            mode=mode_i,
            action=action_i,
            purge_native=purge_i,
            workspace=ws_i,
            workspace_canonical=None,
            stage="parse_args",
            detail=exc.message,
            returncode=exc.returncode,
            source=src_i,
        )

    mode = "apply" if args.apply else "dry-run"

    if args.purge_native and args.action != "delete":
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=args.workspace if isinstance(args.workspace, str) and args.workspace.strip() else None,
            workspace_canonical=None,
            stage="validate_args",
            detail="--purge-native 仅适用于 --action delete，不可与 --action archive 同用。",
            returncode=2,
            source=args.source,
        )

    if not isinstance(args.workspace, str) or not args.workspace.strip() or _has_embedded_nul(args.workspace):
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=args.workspace if isinstance(args.workspace, str) else None,
            workspace_canonical=None,
            stage="validate_args",
            detail="--workspace 不能为空、纯空白或包含非法 NUL 字节（拒绝静默回退到当前工作目录）。",
            returncode=2,
            source=args.source,
        )

    for _flag_name, _flag_val in (
        ("--state-dir", args.state_dir),
        ("--dispatch-ledger", args.dispatch_ledger),
        ("--review-ledger", args.review_ledger),
        ("--mirasim-bin", args.mirasim_bin),
    ):
        if _has_embedded_nul(_flag_val):
            return _emit_audit_error(
                mode=mode,
                action=args.action,
                purge_native=bool(args.purge_native),
                workspace=args.workspace.strip(),
                workspace_canonical=None,
                stage="validate_args",
                detail=f"{_flag_name} 包含非法 NUL 字节。",
                returncode=2,
                source=args.source,
            )

    if not (1 <= int(args.port) <= 65535):
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=args.workspace.strip(),
            workspace_canonical=None,
            stage="validate_args",
            detail=f"--port 须位于 1–65535 之间：{args.port}",
            returncode=2,
            source=args.source,
        )

    op_timeout = int(args.timeout)
    if not (MIN_TIMEOUT_SEC <= op_timeout <= MAX_TIMEOUT_SEC):
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=args.workspace.strip(),
            workspace_canonical=None,
            stage="validate_args",
            detail=f"--timeout 须位于 {MIN_TIMEOUT_SEC}–{MAX_TIMEOUT_SEC} 秒之间：{args.timeout}",
            returncode=2,
            source=args.source,
        )

    list_timeout = max(LIST_SESSIONS_TIMEOUT_SEC, op_timeout) if args.list_timeout is None else int(args.list_timeout)
    if not (MIN_TIMEOUT_SEC <= list_timeout <= MAX_TIMEOUT_SEC):
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=args.workspace.strip(),
            workspace_canonical=None,
            stage="validate_args",
            detail=f"--list-timeout 须位于 {MIN_TIMEOUT_SEC}–{MAX_TIMEOUT_SEC} 秒之间：{args.list_timeout}",
            returncode=2,
            source=args.source,
        )

    di_workers = int(args.workers)
    if not (1 <= di_workers <= MAX_DELETE_INFO_WORKERS):
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=args.workspace.strip(),
            workspace_canonical=None,
            stage="validate_args",
            detail=f"--workers 须位于 1–{MAX_DELETE_INFO_WORKERS} 之间：{args.workers}",
            returncode=2,
            source=args.source,
        )

    try:
        ws_display = display_path(args.workspace.strip(), expand_unc=bool(args.expand_unc))
        ws_path = Path(ws_display)
        ws_is_dir = ws_path.is_dir()
    except (OSError, ValueError) as exc:
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=args.workspace.strip(),
            workspace_canonical=None,
            stage="validate_workspace",
            detail=f"工作区路径非法：{exc}",
            returncode=1,
            source=args.source,
        )
    if not ws_is_dir:
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=ws_display,
            workspace_canonical=None,
            stage="validate_workspace",
            detail=f"工作区目录不存在：{ws_display}",
            returncode=1,
            source=args.source,
        )

    ws_canon = canonical_path(ws_display)
    ws_canon_norm = norm_canonical(ws_display)
    try:
        cards_filter = parse_card_filters(args.card)
    except ValueError as exc:
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=ws_display,
            workspace_canonical=ws_canon,
            stage="validate_args",
            detail=str(exc),
            returncode=2,
            reason="invalid_card_filter",
            source=args.source,
        )
    current_sessions = _collect_current_sessions(args.current_session)

    state_dir = Path(args.state_dir).expanduser() if args.state_dir else DEFAULT_STATE_DIR

    # Load workspace-scoped ledgers BEFORE any host calls (fail-closed on any corrupted ledger)
    ledger_norm_cache: dict[str, str | None] = {}
    by_skey, by_cref, _loaded_ledgers, ledger_errors = load_workspace_ledgers(
        ws_canon_norm,
        state_dir,
        args.dispatch_ledger,
        args.review_ledger,
        norm_cache=ledger_norm_cache,
    )
    if ledger_errors:
        err_payload = {
            "ok": False,
            "mode": mode,
            "action": args.action,
            "purge_native": bool(args.purge_native),
            "source": args.source,
            "workspace": ws_display,
            "workspace_canonical": ws_canon,
            "summary": {
                "scanned": 0,
                "candidates": 0,
                "executed": 0,
                "protected": 0,
                "errors": len(ledger_errors),
            },
            "candidates": [],
            "executed": [],
            "protected": [],
            "errors": ledger_errors,
        }
        print(json.dumps(err_payload, ensure_ascii=False, indent=2, allow_nan=False))
        return 1

    try:
        mirasim_cmd = resolve_mirasim_cmd(args.mirasim_bin)
    except SystemExit as exc:
        detail = str(exc.code) if exc.code is not None else "failed to resolve Mirasim CLI"
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=ws_display,
            workspace_canonical=ws_canon,
            stage="resolve_mirasim_cli",
            detail=detail,
            returncode=1,
            source=args.source,
        )

    # Load workspace card statuses
    card_map = scan_workspace_cards(ws_path)

    # Fetch live sessions for this workspace using display path (preserves X:\... unless --expand-unc).
    # Defaults to `--source all` (complete cross-source parent visibility) with generous list timeout.
    list_rc, raw_sessions, list_err = _list_workspace_sessions(
        mirasim_cmd,
        int(args.port),
        ws_display,
        timeout_sec=list_timeout,
        source=args.source,
    )
    if raw_sessions is None:
        return _emit_audit_error(
            mode=mode,
            action=args.action,
            purge_native=bool(args.purge_native),
            workspace=ws_display,
            workspace_canonical=ws_canon,
            stage="list_sessions",
            detail=list_err or "failed to list sessions",
            returncode=1,
            host_returncode=list_rc,
            source=args.source,
        )

    candidates: list[dict[str, Any]] = []
    executed: list[dict[str, Any]] = []
    protected: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    # Slot maps indexed strictly by original raw_sessions position (0..len-1) for 100% deterministic ordering
    raw_protected: dict[int, dict[str, Any]] = {}
    raw_candidates: dict[int, dict[str, Any]] = {}

    def _slot_protect(
        raw_idx: int,
        skey: str | None,
        reason: str,
        detail: str,
        card: str | None,
        phase: str | None,
        run_state: Any = None,
    ) -> None:
        raw_protected[raw_idx] = {
            "sessionKey": skey,
            "reason": reason,
            "detail": detail,
            "card": card,
            "phase": phase,
            "runState": run_state,
        }

    def _evaluate_in_memory(
        sess: dict[str, Any],
        skey: str,
        *,
        eval_parent_keys: set[str],
        eval_duplicate_skeys: set[str],
        eval_by_skey: dict[str, list[LedgerEntry]],
        eval_by_cref: dict[str, list[LedgerEntry]],
        eval_card_map: dict[str, CardStatusInfo],
    ) -> tuple[bool, dict[str, Any]]:
        """Run Guardrails 1-3 on a single valid session dict (shared by Stage 1 and Stage 2.5 re-verify)."""
        phase_val = str(sess.get("phase")).strip() if sess.get("phase") is not None else None
        run_state_val = sess.get("runState")
        spawned_from, _, sp_conflict = _extract_spawned_from_info(sess)
        matched_entries = match_session_to_ledger(sess, eval_by_skey, eval_by_cref)
        quoted_refs = _extract_quoted_refs(sess)
        first_card = next((e.card_id for e in matched_entries if e.card_id), None)

        if skey in eval_duplicate_skeys:
            return False, {
                "sessionKey": skey,
                "reason": "malformed_session_entry",
                "detail": f"sessionKey {skey!r} appeared multiple times in session listing (fail-closed)",
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }

        # Guardrail 1a: self-protection (protects BOTH --current-session AND MIRASIM_SESSION_KEY)
        if skey in current_sessions:
            return False, {
                "sessionKey": skey,
                "reason": "current_session",
                "detail": "matches protected current session identity (--current-session / MIRASIM_SESSION_KEY)",
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }

        # Guardrail 1b: parent-session protection
        if skey in eval_parent_keys:
            return False, {
                "sessionKey": skey,
                "reason": "is_parent_session",
                "detail": "referenced as spawnedFrom parent by another session",
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }

        # Guardrail 1c: strict canonical workspace match (reject embedded NUL / invalid path fail-closed)
        s_workdir = sess.get("workdir")
        if not isinstance(s_workdir, str) or not s_workdir.strip():
            return False, {
                "sessionKey": skey,
                "reason": "other_workspace",
                "detail": "session missing workdir",
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }
        if "\x00" in s_workdir:
            return False, {
                "sessionKey": skey,
                "reason": "malformed_session_entry",
                "detail": "session workdir contains embedded NUL byte (fail-closed)",
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }
        try:
            s_workdir_norm = norm_canonical(s_workdir.strip())
        except (OSError, ValueError) as exc:
            return False, {
                "sessionKey": skey,
                "reason": "malformed_session_entry",
                "detail": f"session workdir invalid path ({exc}; fail-closed)",
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }
        if s_workdir_norm != ws_canon_norm:
            return False, {
                "sessionKey": skey,
                "reason": "other_workspace",
                "detail": f"session workdir {s_workdir!r} != target workspace {ws_canon!r}",
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }

        # Guardrail 1c2: explicit source conflict check when `--source managed` is requested (rejects explicit null too)
        if args.source == "managed" and "source" in sess:
            sess_src = sess.get("source")
            if sess_src != "managed":
                return False, {
                    "sessionKey": skey,
                    "reason": "source_mismatch",
                    "detail": f"session carries explicit source={sess_src!r} while --source managed was requested (fail-closed)",
                    "card": first_card,
                    "phase": phase_val,
                    "runState": run_state_val,
                }

        # Guardrail 1d: spawned-child ONLY (strictly protect ALL top-level sessions without spawnedFrom)
        if sp_conflict:
            return False, {
                "sessionKey": skey,
                "reason": "spawned_from_conflict",
                "detail": sp_conflict,
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }
        if not spawned_from:
            return False, {
                "sessionKey": skey,
                "reason": "top_level_session",
                "detail": "session has no spawnedFrom (top-level sessions are strictly protected even if referenced in workspace ledgers)",
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }

        # Guardrail 2: terminal state ONLY
        is_term, term_reason, term_detail = check_terminal_state(sess)
        if not is_term:
            return False, {
                "sessionKey": skey,
                "reason": term_reason,
                "detail": term_detail,
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }

        if args.action == "archive" and bool(sess.get("archived")) is True:
            return False, {
                "sessionKey": skey,
                "reason": "already_archived",
                "detail": "session is already archived",
                "card": first_card,
                "phase": phase_val,
                "runState": run_state_val,
            }

        # Guardrail 3: definitely useless ONLY (--card narrows scope only, never bypasses safety)
        eligible, use_reason, use_detail, resolved_card = evaluate_usefulness(
            matched_entries,
            eval_card_map,
            cards_filter,
            quoted_refs=quoted_refs,
        )
        if not eligible:
            return False, {
                "sessionKey": skey,
                "reason": use_reason,
                "detail": use_detail,
                "card": resolved_card,
                "phase": phase_val,
                "runState": run_state_val,
            }

        entry_sig = tuple(
            sorted(
                (e.kind, e.fp, e.card_id or "", e.status, e.session_key or "", e.client_ref or "", e.from_history)
                for e in matched_entries
            )
        )
        return True, {
            "skey": skey,
            "phase_val": phase_val,
            "run_state_val": run_state_val,
            "spawned_from": spawned_from,
            "resolved_card": resolved_card,
            "use_reason": use_reason,
            "use_detail": use_detail,
            "list_wt_evidence": _session_item_worktree_evidence(sess),
            "entry_sig": entry_sig,
        }

    # Pre-scan raw_sessions: audit malformed/duplicate entries at their exact raw_idx & collect all parent_keys
    valid_entries: list[tuple[int, str, dict[str, Any]]] = []
    seen_skeys: set[str] = set()
    duplicate_skeys: set[str] = set()
    parent_keys: set[str] = set()
    for raw_idx, item in enumerate(raw_sessions):
        if not isinstance(item, dict):
            _slot_protect(
                raw_idx,
                None,
                "malformed_session_entry",
                f"raw_sessions[{raw_idx}] is not a JSON object (type={type(item).__name__})",
                None,
                None,
                None,
            )
            continue
        _, sp_refs, _ = _extract_spawned_from_info(item)
        for sp_ref in sp_refs:
            parent_keys.add(sp_ref)
        raw_skey = item.get("sessionKey")
        item_phase = str(item.get("phase")).strip() if item.get("phase") is not None else None
        item_run_state = item.get("runState")
        skey, skey_err = _validate_session_key(raw_skey)
        if skey_err is not None or skey is None:
            _slot_protect(
                raw_idx,
                raw_skey if isinstance(raw_skey, str) else None,
                "malformed_session_entry",
                f"raw_sessions[{raw_idx}] {skey_err}",
                None,
                item_phase,
                item_run_state,
            )
            continue
        if skey in seen_skeys:
            duplicate_skeys.add(skey)
            _slot_protect(
                raw_idx,
                skey,
                "malformed_session_entry",
                f"raw_sessions[{raw_idx}] duplicates earlier sessionKey {skey!r} (fail-closed)",
                None,
                item_phase,
                item_run_state,
            )
            continue
        seen_skeys.add(skey)
        valid_entries.append((raw_idx, skey, item))

    # Stage 1: in-memory Guardrails 1-3 (collect pre-candidates for read-only delete-info probes)
    pre_candidates: list[dict[str, Any]] = []
    for raw_idx, skey, sess in valid_entries:
        ok_mem, info = _evaluate_in_memory(
            sess,
            skey,
            eval_parent_keys=parent_keys,
            eval_duplicate_skeys=duplicate_skeys,
            eval_by_skey=by_skey,
            eval_by_cref=by_cref,
            eval_card_map=card_map,
        )
        if not ok_mem:
            raw_protected[raw_idx] = info
            continue
        info["raw_idx"] = raw_idx
        pre_candidates.append(info)

    def _validate_delete_info_payload(
        skey: str,
        di_res: tuple[int, Any, str, str],
        list_wt_evidence: str | None,
    ) -> tuple[bool, str, str]:
        """Validate a `session delete-info` response fail-closed. Returns `(ok, reason, detail)`."""
        di_rc, di_parsed, di_out, di_err = di_res
        if di_rc != 0 or not isinstance(di_parsed, dict):
            return False, "delete_info_failed", f"session delete-info failed (rc={di_rc}): {di_err or di_out or 'invalid JSON'}"

        if (
            ("ok" in di_parsed and di_parsed["ok"] is not True)
            or ("success" in di_parsed and di_parsed["success"] is not True)
            or (di_parsed.get("error") is not None and di_parsed.get("error") != "")
        ):
            return (
                False,
                "delete_info_failed",
                f"session delete-info returned error payload: error={di_parsed.get('error')!r}, ok={di_parsed.get('ok')!r}, success={di_parsed.get('success')!r}",
            )

        for id_key in ("sessionKey", "session_key", "key", "id"):
            if id_key in di_parsed:
                id_val = di_parsed[id_key]
                if not isinstance(id_val, str) or not id_val or id_val != skey:
                    return (
                        False,
                        "delete_info_session_mismatch",
                        f"session delete-info returned {id_key}={id_val!r} != queried sessionKey {skey!r}",
                    )

        if "worktreePath" not in di_parsed:
            return (
                False,
                "delete_info_inconclusive",
                "session delete-info response missing required 'worktreePath' key (fail-closed)",
            )

        wt_path = di_parsed["worktreePath"]
        if wt_path is None or (isinstance(wt_path, str) and wt_path == ""):
            pass
        elif isinstance(wt_path, str):
            if not wt_path.strip():
                return (
                    False,
                    "delete_info_inconclusive",
                    f"session delete-info returned whitespace-only worktreePath={wt_path!r} (fail-closed)",
                )
            return (
                False,
                "has_worktree",
                f"session is bound to worktreePath={wt_path!r} (protected; never passes --remove-worktree)",
            )
        else:
            return (
                False,
                "delete_info_inconclusive",
                f"session delete-info returned non-string non-null worktreePath={wt_path!r} (fail-closed)",
            )

        di_extra_wt = _session_item_worktree_evidence({
            k: v for k, v in di_parsed.items() if k in ("worktree", "hasWorktree", "worktreeBranch", "worktree_path")
        })
        if di_extra_wt is not None:
            return (
                False,
                "has_worktree",
                f"session delete-info indicates active worktree ({di_extra_wt}; never passes --remove-worktree)",
            )

        if list_wt_evidence is not None:
            return (
                False,
                "worktree_evidence_conflict",
                f"{list_wt_evidence}, conflicting with empty delete-info worktreePath (fail-closed)",
            )

        return True, "", ""

    # Stage 2: Guardrail 4 — read-only `session delete-info` probes (concurrent when >1 candidate & workers >1)
    di_results: dict[int, tuple[int, Any, str, str]] = {}
    pc_by_idx: dict[int, dict[str, Any]] = {pc["raw_idx"]: pc for pc in pre_candidates}
    if pre_candidates:
        if len(pre_candidates) == 1 or di_workers == 1:
            for pc in pre_candidates:
                try:
                    di_results[pc["raw_idx"]] = _probe_delete_info(
                        mirasim_cmd,
                        int(args.port),
                        pc["skey"],
                        timeout_sec=op_timeout,
                    )
                except (Exception, SystemExit) as exc:
                    err_msg = f"worker exception: {type(exc).__name__}: {exc}"
                    di_results[pc["raw_idx"]] = (1, None, "", err_msg)
                    errors.append({
                        "stage": "delete_info_worker",
                        "sessionKey": pc["skey"],
                        "reason": "delete_info_worker_exception",
                        "error": err_msg,
                    })
        else:
            max_w = min(di_workers, len(pre_candidates))
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_w) as pool:
                    fut_to_idx = {
                        pool.submit(
                            _probe_delete_info,
                            mirasim_cmd,
                            int(args.port),
                            pc["skey"],
                            timeout_sec=op_timeout,
                        ): pc["raw_idx"]
                        for pc in pre_candidates
                    }
                    for fut in concurrent.futures.as_completed(fut_to_idx):
                        p_idx = fut_to_idx[fut]
                        try:
                            di_results[p_idx] = fut.result()
                        except (Exception, SystemExit) as exc:
                            err_msg = f"worker exception: {type(exc).__name__}: {exc}"
                            di_results[p_idx] = (1, None, "", err_msg)
                            errors.append({
                                "stage": "delete_info_worker",
                                "sessionKey": pc_by_idx[p_idx]["skey"],
                                "reason": "delete_info_worker_exception",
                                "error": err_msg,
                            })
            except Exception as exc:
                errors.append({
                    "stage": "delete_info_pool",
                    "reason": "delete_info_pool_failed",
                    "error": f"concurrent delete-info thread pool failed ({type(exc).__name__}: {exc}); unfinished candidates protected fail-closed",
                })
                for pc in pre_candidates:
                    if pc["raw_idx"] not in di_results:
                        di_results[pc["raw_idx"]] = (
                            1,
                            None,
                            "",
                            f"thread pool failure ({type(exc).__name__}: {exc})",
                        )

    # Replay Guardrail 4 decisions in exact raw_sessions order
    raw_candidate_entry_sigs: dict[int, tuple[Any, ...]] = {}
    for pc in pre_candidates:
        raw_idx = pc["raw_idx"]
        skey = pc["skey"]
        phase_val = pc["phase_val"]
        run_state_val = pc["run_state_val"]
        spawned_from = pc["spawned_from"]
        resolved_card = pc["resolved_card"]
        use_reason = pc["use_reason"]
        use_detail = pc["use_detail"]
        list_wt_evidence = pc["list_wt_evidence"]

        di_res = di_results.get(raw_idx, (1, None, "", "missing delete-info result (fail-closed)"))
        di_ok, di_reason, di_detail = _validate_delete_info_payload(skey, di_res, list_wt_evidence)
        if not di_ok:
            _slot_protect(raw_idx, skey, di_reason, di_detail, resolved_card, phase_val, run_state_val)
            continue

        raw_candidate_entry_sigs[raw_idx] = pc["entry_sig"]
        raw_candidates[raw_idx] = {
            "sessionKey": skey,
            "card": resolved_card,
            "phase": phase_val,
            "runState": run_state_val,
            "reason": use_reason,
            "detail": use_detail,
            "spawnedFrom": spawned_from or None,
            "worktreePath": None,
        }

    # Stage 3 (apply mode only): Per-Candidate Live Pre-Mutation Re-Verification + Sequential Execution
    # Immediately before EACH candidate's mutation:
    #   1) Fresh single-shot `delete-info` probe (catching internal worker exceptions cleanly),
    #   2) Fresh session listing (catching active/running/parent/source changes during delete-info),
    #   3) Local ledgers & live cards AFTER all network waits finish, verifying full snapshot stability
    #      (phase, runState, spawnedFrom, card, reason, and all linked ledger entries).
    # NEVER auto-retry mutations and NEVER pass `--remove-worktree`.
    if args.apply and raw_candidates:
        ordered_apply_indices = sorted(raw_candidates.keys())
        abort_remaining = False
        abort_detail = ""
        for r_idx in ordered_apply_indices:
            c_old = raw_candidates[r_idx]
            skey = c_old["sessionKey"]
            if abort_remaining:
                raw_candidates.pop(r_idx)
                _slot_protect(
                    r_idx,
                    skey,
                    "stale_snapshot_protected",
                    abort_detail,
                    c_old["card"],
                    c_old["phase"],
                    c_old["runState"],
                )
                continue

            # 1) Fresh single-shot `delete-info` probe FIRST (wrapped against unexpected internal exceptions)
            try:
                rv_di_res = _probe_delete_info(
                    mirasim_cmd,
                    int(args.port),
                    skey,
                    timeout_sec=op_timeout,
                    max_timeout_retries=0,
                )
            except (Exception, SystemExit) as exc:
                err_msg = f"final delete-info worker exception: {type(exc).__name__}: {exc}"
                errors.append({
                    "stage": "delete_info_worker",
                    "sessionKey": skey,
                    "reason": "delete_info_worker_exception",
                    "error": err_msg,
                })
                raw_candidates.pop(r_idx)
                _slot_protect(r_idx, skey, "delete_info_failed", f"pre-apply re-verification: {err_msg}", c_old["card"], c_old["phase"], c_old["runState"])
                continue

            # 2) Fresh session listing AFTER delete-info returns (catches host state changes during delete-info)
            rv_list_rc, rv_raw_sessions, rv_list_err = _list_workspace_sessions(
                mirasim_cmd,
                int(args.port),
                ws_display,
                timeout_sec=list_timeout,
                source=args.source,
            )
            if rv_raw_sessions is None:
                errors.append({
                    "stage": "pre_apply_reverify",
                    "sessionKey": skey,
                    "reason": "pre_apply_reverify_failed",
                    "host_returncode": rv_list_rc,
                    "error": rv_list_err or "failed to re-list sessions prior to mutation",
                })
                abort_remaining = True
                abort_detail = "pre-apply re-verification failed (session list unavailable); mutation aborted fail-closed"
                raw_candidates.pop(r_idx)
                _slot_protect(r_idx, skey, "stale_snapshot_protected", abort_detail, c_old["card"], c_old["phase"], c_old["runState"])
                continue

            # 3) Local ledgers & live cards AFTER all network waits finish (closes mid-probe ledger/card race)
            rv_by_skey, rv_by_cref, _rv_paths, rv_ledger_errors = load_workspace_ledgers(
                ws_canon_norm,
                state_dir,
                args.dispatch_ledger,
                args.review_ledger,
                norm_cache=ledger_norm_cache,
            )
            if rv_ledger_errors:
                errors.extend(rv_ledger_errors)
                abort_remaining = True
                abort_detail = "pre-apply re-verification detected corrupted ledger; mutation aborted fail-closed"
                raw_candidates.pop(r_idx)
                _slot_protect(r_idx, skey, "stale_snapshot_protected", abort_detail, c_old["card"], c_old["phase"], c_old["runState"])
                continue

            rv_card_map = scan_workspace_cards(ws_path)
            rv_parent_keys: set[str] = set()
            rv_seen_skeys: set[str] = set()
            rv_dup_skeys: set[str] = set()
            rv_by_live_skey: dict[str, dict[str, Any]] = {}
            for rv_item in rv_raw_sessions:
                if not isinstance(rv_item, dict):
                    continue
                _, rv_sp_refs, _ = _extract_spawned_from_info(rv_item)
                for sp_ref in rv_sp_refs:
                    rv_parent_keys.add(sp_ref)
                rv_skey, rv_skey_err = _validate_session_key(rv_item.get("sessionKey"))
                if rv_skey_err is not None or rv_skey is None:
                    continue
                if rv_skey in rv_seen_skeys:
                    rv_dup_skeys.add(rv_skey)
                    continue
                rv_seen_skeys.add(rv_skey)
                rv_by_live_skey[rv_skey] = rv_item

            live_sess = rv_by_live_skey.get(skey)
            if live_sess is None:
                raw_candidates.pop(r_idx)
                _slot_protect(
                    r_idx,
                    skey,
                    "stale_snapshot_missing",
                    "pre-apply re-verification: session no longer present in fresh listing (fail-closed)",
                    c_old["card"],
                    c_old["phase"],
                    c_old["runState"],
                )
                continue

            ok_rv, rv_info = _evaluate_in_memory(
                live_sess,
                skey,
                eval_parent_keys=rv_parent_keys,
                eval_duplicate_skeys=rv_dup_skeys,
                eval_by_skey=rv_by_skey,
                eval_by_cref=rv_by_cref,
                eval_card_map=rv_card_map,
            )
            if not ok_rv:
                raw_candidates.pop(r_idx)
                rv_info["detail"] = f"pre-apply re-verification: {rv_info['detail']}"
                raw_protected[r_idx] = rv_info
                continue

            # Detect any state/parent/card/reason/linked-ledger-records drift -> protect fail-closed
            old_sig = (
                c_old["phase"],
                c_old["runState"],
                c_old["spawnedFrom"],
                c_old["card"],
                c_old["reason"],
                raw_candidate_entry_sigs.get(r_idx, ()),
            )
            new_sig = (
                rv_info["phase_val"],
                rv_info["run_state_val"],
                rv_info["spawned_from"] or None,
                rv_info["resolved_card"],
                rv_info["use_reason"],
                rv_info["entry_sig"],
            )
            if old_sig != new_sig:
                raw_candidates.pop(r_idx)
                _slot_protect(
                    r_idx,
                    skey,
                    "stale_snapshot_changed",
                    f"pre-apply re-verification detected state/ownership/ledger drift (fail-closed)",
                    rv_info["resolved_card"],
                    rv_info["phase_val"],
                    rv_info["run_state_val"],
                )
                continue

            rv_di_ok, rv_di_reason, rv_di_detail = _validate_delete_info_payload(
                skey, rv_di_res, rv_info["list_wt_evidence"]
            )
            if not rv_di_ok:
                raw_candidates.pop(r_idx)
                _slot_protect(
                    r_idx,
                    skey,
                    rv_di_reason,
                    f"pre-apply re-verification: {rv_di_detail}",
                    rv_info["resolved_card"],
                    rv_info["phase_val"],
                    rv_info["run_state_val"],
                )
                continue

            # 3) All live checks passed -> execute mutation ONCE (NEVER pass --remove-worktree, NEVER auto-retry)
            resolved_card = c_old["card"]
            phase_val = c_old["phase"]
            use_reason = c_old["reason"]
            if args.action == "delete":
                act_subargs = ["session", "delete", "--session", skey]
                if args.purge_native:
                    act_subargs.append("--purge-native")
            else:
                act_subargs = ["session", "archive", "--session", skey]

            act_rc, act_parsed, act_out, act_err = run_mirasim_json(
                mirasim_cmd,
                int(args.port),
                act_subargs,
                timeout_sec=op_timeout,
                strict=True,
            )
            if act_rc != 0:
                errors.append({
                    "sessionKey": skey,
                    "action": args.action,
                    "card": resolved_card,
                    "reason": "host_action_failed",
                    "error": act_err or act_out or f"host {args.action} exited with rc={act_rc}",
                    "result": act_parsed,
                    "returncode": act_rc,
                    "stderr": act_err,
                    "stdout": act_out,
                })
            elif not act_out.strip():
                errors.append({
                    "sessionKey": skey,
                    "action": args.action,
                    "card": resolved_card,
                    "reason": "host_action_unconfirmed",
                    "error": f"host {args.action} exited rc=0 with empty stdout (no confirmation receipt)",
                    "result": act_out,
                    "returncode": act_rc,
                    "stderr": act_err,
                    "stdout": act_out,
                })
            elif act_parsed is None:
                errors.append({
                    "sessionKey": skey,
                    "action": args.action,
                    "card": resolved_card,
                    "reason": "host_action_unconfirmed",
                    "error": f"host {args.action} returned unparseable, non-finite, or duplicate-key JSON receipt",
                    "returncode": act_rc,
                    "stderr": act_err,
                    "stdout": act_out,
                })
            elif not isinstance(act_parsed, dict):
                errors.append({
                    "sessionKey": skey,
                    "action": args.action,
                    "card": resolved_card,
                    "reason": "host_action_unconfirmed",
                    "error": f"host {args.action} returned non-object JSON receipt ({type(act_parsed).__name__})",
                    "result": act_parsed,
                    "returncode": act_rc,
                    "stderr": act_err,
                    "stdout": act_out,
                })
            elif (
                ("ok" in act_parsed and act_parsed["ok"] is not True)
                or ("success" in act_parsed and act_parsed["success"] is not True)
                or (act_parsed.get("error") is not None and act_parsed.get("error") != "")
                or act_parsed.get("deleted") is False
                or act_parsed.get("archived") is False
            ):
                receipt_err = act_parsed.get("error")
                if not receipt_err:
                    if "ok" in act_parsed and act_parsed["ok"] is not True:
                        receipt_err = f"host receipt returned ok={act_parsed['ok']!r}"
                    elif "success" in act_parsed and act_parsed["success"] is not True:
                        receipt_err = f"host receipt returned success={act_parsed['success']!r}"
                    elif act_parsed.get("deleted") is False:
                        receipt_err = "host receipt returned deleted=false"
                    else:
                        receipt_err = "host receipt returned archived=false"
                errors.append({
                    "sessionKey": skey,
                    "action": args.action,
                    "card": resolved_card,
                    "reason": "host_action_failed",
                    "error": str(receipt_err),
                    "result": act_parsed,
                    "returncode": act_rc,
                    "stderr": act_err,
                    "stdout": act_out,
                })
            else:
                act_id_key = "deleted" if args.action == "delete" else "archived"
                other_act_key = "archived" if args.action == "delete" else "deleted"
                conflict_err: str | None = None
                if other_act_key in act_parsed:
                    conflict_err = (
                        f"host {args.action} receipt contains conflicting opposite action field "
                        f"{other_act_key}={act_parsed[other_act_key]!r}"
                    )
                id_mismatch: tuple[str, Any] | None = None
                if conflict_err is None:
                    for id_key in ("sessionKey", "session_key", "key", "id"):
                        if id_key in act_parsed:
                            id_val = act_parsed[id_key]
                            if not isinstance(id_val, str) or not id_val or id_val != skey:
                                id_mismatch = (id_key, id_val)
                                break
                if conflict_err is None and id_mismatch is None:
                    if act_id_key in act_parsed:
                        act_id_val = act_parsed[act_id_key]
                        if act_id_val is True:
                            pass
                        elif isinstance(act_id_val, str) and act_id_val and act_id_val == skey:
                            pass
                        else:
                            id_mismatch = (act_id_key, act_id_val)
                positive_confirmed = (
                    act_parsed.get("ok") is True
                    or act_parsed.get("success") is True
                    or act_parsed.get(act_id_key) is True
                    or (
                        isinstance(act_parsed.get(act_id_key), str)
                        and bool(act_parsed[act_id_key])
                        and act_parsed[act_id_key] == skey
                    )
                )
                if conflict_err is not None:
                    errors.append({
                        "sessionKey": skey,
                        "action": args.action,
                        "card": resolved_card,
                        "reason": "host_action_unconfirmed",
                        "error": conflict_err,
                        "result": act_parsed,
                        "returncode": act_rc,
                        "stderr": act_err,
                        "stdout": act_out,
                    })
                elif id_mismatch is not None:
                    errors.append({
                        "sessionKey": skey,
                        "action": args.action,
                        "card": resolved_card,
                        "reason": "host_action_unconfirmed",
                        "error": (
                            f"host {args.action} receipt {id_mismatch[0]}={id_mismatch[1]!r} "
                            f"does not match target sessionKey {skey!r}"
                        ),
                        "result": act_parsed,
                        "returncode": act_rc,
                        "stderr": act_err,
                        "stdout": act_out,
                    })
                elif not positive_confirmed:
                    errors.append({
                        "sessionKey": skey,
                        "action": args.action,
                        "card": resolved_card,
                        "reason": "host_action_unconfirmed",
                        "error": (
                            f"host {args.action} JSON receipt lacks explicit positive confirmation "
                            f"(expected ok=true, success=true, or {act_id_key}=true/{skey!r})"
                        ),
                        "result": act_parsed,
                        "returncode": act_rc,
                        "stderr": act_err,
                        "stdout": act_out,
                    })
                else:
                    executed.append({
                        "sessionKey": skey,
                        "action": args.action,
                        "purge_native": bool(args.purge_native) if args.action == "delete" else False,
                        "card": resolved_card,
                        "phase": phase_val,
                        "reason": use_reason,
                        "result": act_parsed,
                    })

    # Assemble protected[] and candidates[] strictly in raw_sessions index order (0..len-1)
    for raw_idx in range(len(raw_sessions)):
        if raw_idx in raw_protected:
            protected.append(raw_protected[raw_idx])
        elif raw_idx in raw_candidates:
            candidates.append(raw_candidates[raw_idx])

    # Guardrail 5: structured audit JSON (strict RFC 8259 via allow_nan=False)
    audit_payload = {
        "ok": len(errors) == 0,
        "mode": mode,
        "action": args.action,
        "purge_native": bool(args.purge_native),
        "source": args.source,
        "workspace": ws_display,
        "workspace_canonical": ws_canon,
        "summary": {
            "scanned": len(raw_sessions),
            "candidates": len(candidates),
            "executed": len(executed),
            "protected": len(protected),
            "errors": len(errors),
        },
        "candidates": candidates,
        "executed": executed,
        "protected": protected,
        "errors": errors,
    }
    print(json.dumps(audit_payload, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if audit_payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
