#!/usr/bin/env python3
"""Atomic, idempotent new-window executor dispatcher for Mirasim.

Implements a strict two-phase human-confirmation gate and OS-level atomic locking so a
controller agent can NEVER silently open execution windows or double-dispatch a task card:

Phase 1 (`--dry-run`, default safe mode):
  - Validates card status (`⬜可派`), extracts execution prompt SHA-256, checks Mirasim
    agent/catalog/route (`ownOnly`) compatibility, and blocks `--worktree`/`--branch` on
    non-Git workspaces.
  - Generates a 128-bit cryptographic one-time `nonce` with 30-minute expiry (`--ttl`),
    binds the full canonical contract (including `nonce/issued_at/expires_at/route/branch/
    worktree/mode/agent/model/effort/card/prompt_sha`) with `contract_sha256` and
    `contract_hmac` (keyed by an auto-generated random 256-bit `<state_dir>/hmac.key`),
    and atomically persists (`tmp + fsync + os.replace`) to
    `<state_dir>/dispatch-confirmations/<nonce>.json`.
  - Creates NO lock, writes NO dispatch ledger, and opens NO window.

Phase 2 (`--confirm-nonce <nonce>`):
  - [G1] Atomically consumes `<nonce>` (verifies `contract_sha256` + `contract_hmac` + full
    contract fields + live re-hashed card prompt SHA, single-use `O_EXCL` claim +
    `used=true`, unexpired).
  - [G2-G4] Re-validates card `⬜可派`, agent/catalog/route, and Git worktree gate.
  - [G5] Acquires dual OS-level `O_EXCL` locks in strict order:
      1. Card-level mutex lock `card_<card_key>.lock` (prevents same-card multi-model race)
      2. Idempotency lock `dispatch_<fp>.lock` (prevents same-fingerprint re-entry)
    Checks ledger and writes `status = "pending"` via an `O_EXCL` ledger transaction lock
    (`<ledger_path>.lock`: re-read -> merge single record -> fsync -> `os.replace` -> unlock).
  - [G6] Either invokes `mirasim ui-cli prompt` (`--mode cli`) and atomically transitions
    ledger to `success` or `failure` before releasing both locks, OR returns a locked MCP
    dispatch contract (`--mode mcp-lock`, recording `detached_hold=True` + `hold_ttl_sec`,
    with `newWorktree` formatted as `{branch?}` object schema) finalized via `--commit` / `--fail`.
  - Never auto-approves interactive permission prompts or questions.

Rework Loop (Clean New-Window Rework):
  - `--dry-run --rework` / `--confirm-nonce`: human-confirmed clean new-window rework
    (allows `🔵待收口`, `🟡待复核`, `⛔退回`, `⬜可派`; blocks `⏳`/`✅`/`🗄️`/`🟠`/`⏸️`).
  - `--max-rework-rounds N` / `--rework-until <ISO>` (at initial dry-run or via `--grant-rework`):
    authorizes `--auto-rework` within strict round and deadline bounds; unauthorized,
    expired, or over-limit `--auto-rework` calls hard-block (`ok=false`, non-zero rc).
  - `--review-report <path>`: when `--rework-note` is omitted, automatically extracts and
    safely truncates the `## 会出错` section into the rework prompt.

Path Handling:
  - Preserves Windows mapped drive letters (e.g. `X:\\proj`) in external `workdir` and prompt
    text by default (opt-in `--expand-unc` to resolve symlinks/UNC), while always using
    canonical paths internally for fingerprints, lock keys, contract checks, and reconciliation.

Recovery & Governance:
  - `--status`: inspects `pending` / `success` / `failure` / `voided` / `superseded` records and active locks.
  - `--reconcile`: reconciles dead/expired `pending` records against live `ui-cli sessions`
    (verifying canonical `workdir`, strict raw `clientRef` priority, and ambiguity protection;
    respecting `detached_hold=True` within `hold_ttl_sec` grace window) AND reclaims orphan locks.
  - `--void <fp> --reason "..."`: manually transitions a record to `voided` while preserving
    full audit history and removing stale locks.

Pure Python standard library; cross-platform (Windows / macOS / Linux); zero personal hardcoding.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

NONCE_RE = re.compile(r"^[0-9a-f]{32}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
DISALLOW_STATUS_MARKERS = (
    "⏳", "🟡", "🔵", "✅", "⛔", "🗄️", "🟠", "⏸", "⏸️",
    "执行中", "待复核", "待收口", "已收口", "退回", "作废", "待裁定", "暂缓",
)
DISALLOW_REWORK_STATUS_MARKERS = (
    "⏳", "✅", "🗄️", "🟠", "⏸", "⏸️",
    "执行中", "已收口", "作废", "待裁定", "暂缓",
)
DEFAULT_HOLD_TTL_SEC = 600
LEDGER_LOCK_TIMEOUT_SEC = 15.0
LEDGER_LOCK_STALE_SEC = 30.0
REWORK_NOTE_MAX_CHARS = 1200

CONTRACT_SIGNED_FIELDS: tuple[str, ...] = (
    "nonce",
    "fp",
    "card_key",
    "card_id",
    "card_path",
    "exec_prompt_sha",
    "workspace",
    "agent",
    "model",
    "effort",
    "route",
    "assistant",
    "worktree",
    "branch",
    "mode",
    "round",
    "issued_at",
    "created_at",
    "expires_at",
)
CONTRACT_OPTIONAL_SIGNED_FIELDS: tuple[str, ...] = (
    "swarm",
    "swarm_models",
    "rework",
    "parent_fp",
    "max_rework_rounds",
    "rework_until",
    "review_report",
    "rework_note",
    "workspace_canonical",
    "card_path_canonical",
)
DEFAULT_SWARM_MODELS: tuple[str, ...] = (
    "gemini-4-neon-high",
    "gemini-4-carbon-medium",
    "gemini-4-hydrogen-low",
)
CONTRACT_ALLOWED_KEYS: frozenset[str] = (
    frozenset(CONTRACT_SIGNED_FIELDS)
    | frozenset(CONTRACT_OPTIONAL_SIGNED_FIELDS)
    | frozenset({"contract_sha256", "contract_hmac", "used", "used_at"})
)


def parse_swarm_models(raw: str | None) -> list[str] | None:
    if raw is None or not raw.strip():
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    if not items:
        raise SystemExit("[ERROR] --swarm-models 不能为空列表。")
    deduped: list[str] = []
    for item in items:
        if item not in deduped:
            deduped.append(item)
    return deduped


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def display_path(p: str | Path, *, expand_unc: bool = False) -> Path:
    """Return user-facing absolute Path without unintended Windows mapped-drive -> UNC expansion.

    By default (`expand_unc=False`), uses `os.path.abspath(os.path.expanduser(...))` so mapped
    drives such as `X:\\proj` remain `X:\\proj` instead of expanding to `\\\\server\\share\\proj`.
    """
    raw = os.path.expanduser(str(p))
    if expand_unc:
        try:
            return Path(raw).resolve()
        except OSError:
            return Path(os.path.abspath(raw))
    return Path(os.path.abspath(raw))


def canonical_path(p: str | Path) -> str:
    """Return canonical resolved path string for internal fingerprints and identity checks."""
    raw = os.path.expanduser(str(p))
    try:
        return str(Path(raw).resolve())
    except OSError:
        return os.path.abspath(raw)


def norm_canonical_path(p: str | Path) -> str:
    """Return case/separator-normalized canonical path for reliable cross-path comparison."""
    s = str(p).strip()
    if not s:
        return ""
    return os.path.normcase(os.path.normpath(canonical_path(s)))


def _safe_rel_card(card_path: Path, ws: Path) -> str:
    try:
        return card_path.relative_to(ws).as_posix()
    except ValueError:
        try:
            return Path(canonical_path(card_path)).relative_to(Path(canonical_path(ws))).as_posix()
        except ValueError:
            return card_path.name


def parse_max_rework_rounds(raw: int | None) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or int(raw) < 1:
        raise SystemExit("[ERROR] --max-rework-rounds 必须为 >= 1 的正整数。")
    return int(raw)


def parse_rework_until(raw: str | None) -> str | None:
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        raise SystemExit("[ERROR] --rework-until 不能为空字符串。")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception as exc:
        raise SystemExit(
            f"[ERROR] --rework-until 时间格式无效（需 ISO-8601，如 2026-12-27T09:00:00+08:00）：{raw!r}"
        ) from exc
    if dt.tzinfo is None:
        local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        dt = dt.replace(tzinfo=local_tz)
    return dt.isoformat()


def extract_review_report_issues(
    report_path_raw: str | None,
    ws: Path,
    *,
    max_chars: int = REWORK_NOTE_MAX_CHARS,
) -> str | None:
    """Safely extract the `## 会出错` section from a review report when `--rework-note` is omitted."""
    if not report_path_raw or not report_path_raw.strip():
        return None
    rp = Path(os.path.expanduser(report_path_raw.strip()))
    if not rp.is_absolute():
        rp = ws / rp
    if not rp.is_file():
        return None
    try:
        raw = rp.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    in_fence = False
    fence_char = ""
    fence_len = 0
    capturing = False
    captured: list[str] = []

    for line in lines:
        stripped_l = line.lstrip(" ")
        indent = len(line) - len(stripped_l)
        if indent <= 3:
            m_fence = re.match(r"^(`{3,}|~{3,})", stripped_l)
            if m_fence:
                marker = m_fence.group(1)
                if not in_fence:
                    in_fence = True
                    fence_char = marker[0]
                    fence_len = len(marker)
                elif (
                    marker[0] == fence_char
                    and len(marker) >= fence_len
                    and stripped_l[len(marker):].strip() == ""
                ):
                    in_fence = False
                    fence_char = ""
                    fence_len = 0

        if not in_fence and re.match(r"^##(?!#)\s*", line):
            if capturing:
                break
            if re.match(r"^##\s+会出错(?:\s|[（(：:—–-]|$)", line):
                capturing = True
                continue
        if capturing:
            captured.append(line)

    if not captured:
        return None

    body = "\n".join(captured)
    # Strip ANSI escape sequences and C0/C1 control characters (keeping \n and \t)
    body = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", body)
    body = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", "", body).strip()
    if not body:
        return None
    if len(body) > max_chars:
        suffix = "…（已安全截断）"
        cut = max(1, max_chars - len(suffix))
        body = body[:cut].rstrip() + suffix
    return body


class DispatchBlockedError(Exception):
    """Structured fail-closed gate error converted into JSON `ok=false` + rc=1."""

    def __init__(self, action: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.action = action
        self.message = message
        self.extra = extra


def _emit_blocked(action: str, message: str, **extra: Any) -> int:
    payload: dict[str, Any] = {
        "ok": False,
        "action": action,
        "error": message,
        **extra,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print(message, file=sys.stderr)
    return 1


def _record_workspace_canonical(rec: dict[str, Any]) -> str:
    raw = rec.get("workspace_canonical") or rec.get("workspace")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    return norm_canonical_path(raw)


def _record_card_path_canonical(rec: dict[str, Any]) -> str:
    raw = rec.get("card_path_canonical") or rec.get("card_path")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    return norm_canonical_path(raw)


def _record_matches_target_scope(
    rec: dict[str, Any],
    *,
    expected_ws_canon: str,
    expected_card_key: str,
    expected_card_id: str | None = None,
    expected_card_path_canon: str | None = None,
) -> tuple[bool, str, str]:
    """Verify a ledger record belongs to the exact target canonical workspace & card."""
    rec_ws = _record_workspace_canonical(rec)
    if not rec_ws or rec_ws != expected_ws_canon:
        return (
            False,
            "REWORK_CHAIN_WORKSPACE_MISMATCH",
            f"记录工作区与当前目标工作区不匹配（record_ws={rec.get('workspace')!r}）",
        )
    rec_ck = str(rec.get("card_key") or "").strip()
    if not rec_ck or rec_ck != expected_card_key:
        return (
            False,
            "REWORK_CARD_MISMATCH",
            f"记录 card_key 与当前任务卡不匹配（record_card_key={rec_ck!r}, expected={expected_card_key!r}）",
        )
    if expected_card_id is not None:
        rec_cid = str(rec.get("card_id") or "").strip()
        if not rec_cid or rec_cid.lower() != expected_card_id.strip().lower():
            return (
                False,
                "REWORK_CARD_MISMATCH",
                f"记录卡号与当前任务卡不匹配（record_card_id={rec_cid!r}, expected={expected_card_id!r}）",
            )
    if expected_card_path_canon:
        rec_cp = _record_card_path_canonical(rec)
        if rec_cp and rec_cp != expected_card_path_canon:
            return (
                False,
                "REWORK_CARD_MISMATCH",
                f"记录任务卡路径与当前任务卡不匹配（record_card_path={rec.get('card_path')!r}）",
            )
    return True, "", ""


def validate_rework_chain(
    records: dict[str, Any],
    start_fp: str,
    *,
    expected_ws_canon: str,
    expected_card_key: str,
    expected_card_id: str | None = None,
    expected_card_path_canon: str | None = None,
    require_valid_status: bool = True,
) -> tuple[list[tuple[str, dict[str, Any]]], str, dict[str, Any]]:
    """Fail-closed validation of the ENTIRE authorization chain from `start_fp` up to root.

    Verifies:
      - No missing direct parent, intermediate ancestor, or root record.
      - No cycles in `parent_fp` links.
      - No initial record (`rework is False`) illegally carrying a `parent_fp`.
      - EVERY record in the chain matches `expected_ws_canon`, `expected_card_key`,
        normalized `expected_card_id`, and `expected_card_path_canon` (when available).
      - EVERY record's cached `root_fp` / `rework_root_fp` (if present) equals the actual
        walked `root_fp` (never blindly trusting a child's cached root or rework auth).
      - Every record in the chain has status in `("success", "superseded")` when required.
    """
    if not isinstance(start_fp, str) or not start_fp.strip():
        raise DispatchBlockedError(
            "REWORK_INVALID_PARENT_FP",
            "[BLOCKED] G1-REWORK 父派发指纹 parent_fp 无效或为空。",
        )

    cur_fp = start_fp.strip()
    visited: set[str] = set()
    chain: list[tuple[str, dict[str, Any]]] = []

    while True:
        if cur_fp in visited:
            raise DispatchBlockedError(
                "REWORK_CHAIN_CYCLE",
                f"[BLOCKED] G1-REWORK 返修授权链存在环路（重复命中 fp={cur_fp}），拒绝继续。",
                parent_fp=start_fp,
                cycle_fp=cur_fp,
            )
        visited.add(cur_fp)

        rec = records.get(cur_fp)
        if not isinstance(rec, dict):
            if cur_fp == start_fp.strip():
                raise DispatchBlockedError(
                    "REWORK_PARENT_NOT_FOUND",
                    f"[BLOCKED] G1-REWORK 账本中未找到父派发记录 parent_fp={cur_fp}。",
                    parent_fp=cur_fp,
                )
            raise DispatchBlockedError(
                "REWORK_CHAIN_BROKEN",
                f"[BLOCKED] G1-REWORK 返修授权链断裂：缺少祖先/根记录 fp={cur_fp}。",
                parent_fp=start_fp,
                missing_fp=cur_fp,
            )

        rec_fp_field = rec.get("fp")
        if rec_fp_field is not None and str(rec_fp_field).strip() != cur_fp:
            raise DispatchBlockedError(
                "REWORK_CHAIN_INVALID",
                f"[BLOCKED] G1-REWORK 返修授权链记录损坏：键 {cur_fp} 与内部 fp={rec_fp_field!r} 不一致。",
                parent_fp=start_fp,
                node_fp=cur_fp,
            )

        scope_ok, scope_code, scope_reason = _record_matches_target_scope(
            rec,
            expected_ws_canon=expected_ws_canon,
            expected_card_key=expected_card_key,
            expected_card_id=expected_card_id,
            expected_card_path_canon=expected_card_path_canon,
        )
        if not scope_ok:
            raise DispatchBlockedError(
                scope_code,
                f"[BLOCKED] G1-REWORK 返修授权链节点 fp={cur_fp} 跨卡或跨工作区校验失败：{scope_reason}",
                parent_fp=start_fp,
                node_fp=cur_fp,
                card_id=expected_card_id,
            )

        if require_valid_status and rec.get("status") not in ("success", "superseded"):
            raise DispatchBlockedError(
                "REWORK_PARENT_INVALID_STATUS",
                f"[BLOCKED] G1-REWORK 返修授权链节点 fp={cur_fp} 状态为 {rec.get('status')!r}，"
                "全链记录均须为已启动状态（success/superseded）。",
                parent_fp=start_fp,
                node_fp=cur_fp,
                node_status=rec.get("status"),
            )

        raw_parent = rec.get("parent_fp")
        if raw_parent is not None:
            if not isinstance(raw_parent, str) or not raw_parent.strip():
                raise DispatchBlockedError(
                    "REWORK_CHAIN_INVALID",
                    f"[BLOCKED] G1-REWORK 返修授权链节点 fp={cur_fp} 的 parent_fp 字段非法：{raw_parent!r}。",
                    parent_fp=start_fp,
                    node_fp=cur_fp,
                )
            if rec.get("rework") is not True:
                raise DispatchBlockedError(
                    "REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL",
                    f"[BLOCKED] G1-REWORK 首派记录 fp={cur_fp} 异常携带 parent_fp={raw_parent!r}，"
                    "禁止借用或继承其他派发授权链。",
                    parent_fp=start_fp,
                    node_fp=cur_fp,
                    illegal_parent_fp=raw_parent,
                )
            next_parent: str | None = raw_parent.strip()
        else:
            next_parent = None

        chain.append((cur_fp, rec))
        if next_parent is None:
            break
        cur_fp = next_parent

    actual_root_fp, root_rec = chain[-1]

    # Verify cached root_fp / rework_root_fp on EVERY node in chain matches actual walked root
    for node_fp, node_rec in chain:
        for root_key in ("root_fp", "rework_root_fp"):
            cached = node_rec.get(root_key)
            if cached is not None:
                if not isinstance(cached, str) or cached.strip() != actual_root_fp:
                    raise DispatchBlockedError(
                        "REWORK_ROOT_MISMATCH",
                        f"[BLOCKED] G1-REWORK 节点 fp={node_fp} 缓存的 {root_key}={cached!r} "
                        f"与实走根记录 {actual_root_fp!r} 不一致，拒绝借用未核验根授权。",
                        parent_fp=start_fp,
                        node_fp=node_fp,
                        cached_root_fp=cached,
                        actual_root_fp=actual_root_fp,
                    )

    return chain, actual_root_fp, root_rec


def _resolve_root_rework_budget(root_rec: dict[str, Any]) -> tuple[int | None, str | None]:
    """Read `(max_rework_rounds, rework_until)` strictly from the verified root record."""
    max_rounds = root_rec.get("max_rework_rounds")
    if max_rounds is not None:
        if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or max_rounds < 1:
            raise DispatchBlockedError(
                "REWORK_CHAIN_INVALID",
                f"[BLOCKED] G1-REWORK 根记录 max_rework_rounds 字段非法：{max_rounds!r}。",
            )
    until = root_rec.get("rework_until")
    if until is not None and (not isinstance(until, str) or not until.strip()):
        raise DispatchBlockedError(
            "REWORK_CHAIN_INVALID",
            f"[BLOCKED] G1-REWORK 根记录 rework_until 字段非法：{until!r}。",
        )
    return max_rounds, until


def _count_root_rework_usage(
    records: dict[str, Any],
    *,
    expected_ws_canon: str,
    expected_card_key: str,
    expected_card_id: str,
    expected_card_path_canon: str,
    verified_root_fp: str,
    root_rec: dict[str, Any],
    parent_rec: dict[str, Any],
) -> tuple[int, int, int]:
    """Compute `(max_existing_round_for_card, root_round, rework_count_under_root)` strictly scoped."""
    root_round = int(root_rec.get("round", 1))
    max_existing_round = max(root_round, int(parent_rec.get("round", 1)))
    rework_count_under_root = 0

    for rec_fp, rec in records.items():
        if not isinstance(rec, dict):
            continue
        if rec.get("status") not in ("success", "pending", "superseded"):
            continue
        ok, _, _ = _record_matches_target_scope(
            rec,
            expected_ws_canon=expected_ws_canon,
            expected_card_key=expected_card_key,
            expected_card_id=expected_card_id,
            expected_card_path_canon=expected_card_path_canon,
        )
        if not ok:
            continue
        max_existing_round = max(max_existing_round, int(rec.get("round", 1)))
        rec_root = rec.get("root_fp")
        if rec_fp != verified_root_fp and isinstance(rec_root, str) and rec_root.strip() == verified_root_fp:
            rework_count_under_root += 1

    return max_existing_round, root_round, rework_count_under_root


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        last_err: OSError | None = None
        for attempt in range(15):
            try:
                os.replace(tmp_path, path)
                last_err = None
                break
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.01 * (attempt + 1))
        if last_err is not None:
            raise last_err
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _reclaim_stale_lock_file(lock_path: Path) -> None:
    stale_tmp = lock_path.parent / f".{lock_path.name}.stale.{os.getpid()}.{secrets.token_hex(4)}"
    try:
        os.rename(lock_path, stale_tmp)
    except OSError:
        return
    try:
        stale_tmp.unlink()
    except OSError:
        pass


def _unlink_with_retry(path: Path, attempts: int = 40, delay_sec: float = 0.005) -> bool:
    for _ in range(attempts):
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
        except PermissionError:
            time.sleep(delay_sec)
        except OSError:
            return False
    return False


def acquire_retry_excl_lock(
    lock_path: Path,
    *,
    kind: str,
    timeout_sec: float = LEDGER_LOCK_TIMEOUT_SEC,
    stale_sec: float = LEDGER_LOCK_STALE_SEC,
) -> str:
    """Acquire an OS-level O_EXCL lock with exponential backoff, timeout, and stale recovery."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(12)
    deadline = time.monotonic() + max(0.5, timeout_sec)
    backoff = 0.005
    attempts = 0

    while True:
        attempts += 1
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            fd = os.open(str(lock_path), flags, 0o600)
        except (FileExistsError, PermissionError) as exc:
            is_perm_transient = isinstance(exc, PermissionError)
            mtime_age = 0.0
            if not is_perm_transient:
                try:
                    st = lock_path.stat()
                    mtime_age = max(0.0, time.time() - st.st_mtime)
                except OSError:
                    mtime_age = 0.0

            # Avoid opening lock_path during normal millisecond-scale contention (prevents Windows WinError 32)
            if not is_perm_transient and (mtime_age >= 0.25 or attempts >= 8):
                now = utc_now()
                is_stale = False
                try:
                    raw_txt = lock_path.read_text(encoding="utf-8", errors="replace").strip()
                    meta = json.loads(raw_txt) if raw_txt else None
                except Exception:
                    meta = None

                if isinstance(meta, dict):
                    holder_pid = meta.get("pid")
                    acq_dt = parse_iso(meta.get("acquired_at"))
                    age = (now - acq_dt).total_seconds() if acq_dt else mtime_age
                    if isinstance(holder_pid, int) and holder_pid > 0 and not is_pid_alive(holder_pid):
                        is_stale = True
                    elif age > stale_sec:
                        is_stale = True
                elif mtime_age > max(2.0, stale_sec):
                    is_stale = True

                if is_stale:
                    _reclaim_stale_lock_file(lock_path)
                    continue

            if time.monotonic() >= deadline:
                raise SystemExit(
                    f"[ERROR] 获取事务写锁超时（{lock_path}，timeout={timeout_sec}s），请检查是否存在异常持锁进程。"
                )
            jitter = secrets.randbelow(8) / 1000.0
            time.sleep(backoff + jitter)
            backoff = min(0.06, backoff * 1.4)
            continue

        try:
            payload = {
                "kind": kind,
                "pid": os.getpid(),
                "token": token,
                "acquired_at": utc_now_iso(),
            }
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            return token
        except Exception:
            _unlink_with_retry(lock_path, attempts=10)
            raise


def release_retry_excl_lock(lock_path: Path, token: str) -> None:
    try:
        if not lock_path.exists():
            return
        try:
            meta = json.loads(lock_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict) and meta.get("token") not in (None, token):
                return
        except Exception:
            pass
        _unlink_with_retry(lock_path)
    except OSError:
        pass


def get_or_create_hmac_key(key_path: Path) -> bytes:
    """Load or atomically create a random 256-bit HMAC key at <state_dir>/hmac.key."""
    lock_path = Path(f"{key_path}.lock")
    token = acquire_retry_excl_lock(lock_path, kind="hmac_key")
    try:
        if key_path.is_file():
            raw = key_path.read_text(encoding="utf-8").strip()
            if HEX64_RE.match(raw):
                return bytes.fromhex(raw)
        key_bytes = secrets.token_bytes(32)
        key_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = key_path.parent / f".{key_path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(key_bytes.hex() + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, key_path)
            try:
                os.chmod(key_path, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise
        return key_bytes
    finally:
        release_retry_excl_lock(lock_path, token)


def load_hmac_key_readonly(key_path: Path) -> bytes:
    """Load existing 256-bit HMAC key for verification; never silently recreate."""
    if not key_path.is_file():
        raise SystemExit(
            f"[BLOCKED] G1 缺少 HMAC 密钥文件（{key_path}），无法校验确认合同完整性（疑似状态目录异常或被篡改）。"
        )
    try:
        raw = key_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SystemExit(f"[BLOCKED] G1 无法读取 HMAC 密钥文件（{key_path}）：{exc}") from exc
    if not HEX64_RE.match(raw):
        raise SystemExit(f"[BLOCKED] G1 HMAC 密钥文件格式非法或已损坏（{key_path}）。")
    return bytes.fromhex(raw)


def compute_contract_integrity(contract: dict[str, Any], hmac_key: bytes) -> tuple[str, str]:
    """Compute canonical SHA-256 and HMAC-SHA256 over the full confirmation contract."""
    payload = {field: contract[field] for field in CONTRACT_SIGNED_FIELDS}
    for opt_field in CONTRACT_OPTIONAL_SIGNED_FIELDS:
        if opt_field in contract:
            payload[opt_field] = contract[opt_field]
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    digest_sha = hashlib.sha256(canonical).hexdigest()
    digest_hmac = hmac.new(hmac_key, canonical, hashlib.sha256).hexdigest()
    return digest_sha, digest_hmac


def is_pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def resolve_mirasim_cmd(override: str | None = None) -> list[str]:
    if override:
        p = Path(override).expanduser()
        if p.exists():
            if p.suffix.lower() == ".py":
                return [sys.executable, str(p)]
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
        candidates = (home_bin / "mirasim.cmd", home_bin / "mirasim.exe", home_bin / "mirasim")
    else:
        candidates = (home_bin / "mirasim",)

    for cand in candidates:
        if cand.is_file():
            return [str(cand)]

    which = shutil.which("mirasim")
    if which:
        return [which]

    raise SystemExit(
        "[ERROR] 未找到 Mirasim CLI（已探测 ~/.mirasim/bin/mirasim[.cmd] 与 PATH）；"
        "请确认已安装 Mirasim 或通过 --mirasim-cmd 指定路径。"
    )


def parse_json_output(stdout: str) -> Any:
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
        return json.loads(text[start:])
    except Exception:
        return None


def run_mirasim_json(mirasim_cmd: list[str], port: int, subargs: list[str]) -> tuple[int, Any, str, str]:
    cmd = [*mirasim_cmd, "ui-cli", "--port", str(port), *subargs]
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    parsed = parse_json_output(proc.stdout)
    return proc.returncode, parsed, proc.stdout.strip(), proc.stderr.strip()


def get_paths(state_dir_arg: str | None, state_path_arg: str | None) -> dict[str, Path]:
    base = Path(state_dir_arg).expanduser() if state_dir_arg else (Path.home() / ".mirasim")
    ledger = Path(state_path_arg).expanduser() if state_path_arg else (base / "executor-dispatcher-state.json")
    return {
        "base": base,
        "ledger": ledger,
        "confirmations": base / "dispatch-confirmations",
        "locks": base / "locks",
        "hmac_key": base / "hmac.key",
    }


def load_ledger(ledger_path: Path, *, strict: bool = False) -> dict[str, Any]:
    if not ledger_path.is_file():
        return {"version": 1, "records": {}}
    last_err: Exception | None = None
    for attempt in range(10):
        try:
            raw = ledger_path.read_text(encoding="utf-8")
            data = json.loads(raw)
            if isinstance(data, dict):
                data.setdefault("version", 1)
                if not isinstance(data.get("records"), dict):
                    data["records"] = {}
                return data
            if strict:
                raise SystemExit(f"[ERROR] 账本文件顶层非 JSON 对象：{ledger_path}")
            return {"version": 1, "records": {}}
        except PermissionError as exc:
            last_err = exc
            time.sleep(0.01 * (attempt + 1))
        except Exception as exc:
            if strict:
                raise SystemExit(f"[ERROR] 账本文件读取或解析失败（{ledger_path}）：{exc}") from exc
            return {"version": 1, "records": {}}
    if strict and last_err is not None:
        raise SystemExit(f"[ERROR] 账本文件读取失败（{ledger_path}）：{last_err}") from last_err
    return {"version": 1, "records": {}}


def update_ledger_atomic(
    ledger_path: Path,
    mutator: Callable[[dict[str, Any]], tuple[bool, Any]],
) -> Any:
    """Serialize shared ledger read-modify-write under an O_EXCL lock (<ledger_path>.lock)."""
    lock_path = Path(f"{ledger_path}.lock")
    token = acquire_retry_excl_lock(lock_path, kind="executor_ledger")
    try:
        ledger = load_ledger(ledger_path, strict=True)
        changed, result = mutator(ledger)
        if changed:
            atomic_write_json(ledger_path, ledger)
        return result
    finally:
        release_retry_excl_lock(lock_path, token)


def find_card(workspace: Path, card_id: str) -> Path:
    pattern = re.compile(rf"^{re.escape(card_id)}(?:[_\-\s\.]|$)", re.IGNORECASE)
    candidates: list[Path] = []
    search_dirs: list[Path] = [Path("文档") / "任务卡", Path("任务卡")]

    hc_path = workspace / "handoff_config.json"
    if hc_path.is_file():
        try:
            hc = json.loads(hc_path.read_text(encoding="utf-8"))
            if isinstance(hc, dict):
                if hc.get("cards_dir"):
                    search_dirs.insert(0, Path(str(hc["cards_dir"])))
                elif hc.get("docs_dir"):
                    search_dirs.insert(0, Path(str(hc["docs_dir"])) / "任务卡")
        except Exception:
            pass

    seen: set[str] = set()
    for rel in search_dirs:
        d = workspace / rel
        if d.is_dir():
            for f in sorted(d.glob("*.md")):
                rf = norm_canonical_path(f)
                if rf not in seen and pattern.match(f.stem):
                    seen.add(rf)
                    candidates.append(Path(os.path.abspath(str(f))))
    if not candidates:
        raise SystemExit(f"[ERROR] 未在 {workspace} 下找到卡号 {card_id} 对应的任务卡。")
    if len(candidates) > 1:
        names = ", ".join(str(p) for p in candidates)
        raise SystemExit(f"[ERROR] 卡号 {card_id} 匹配到多张任务卡：{names}")
    return candidates[0]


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


def strip_fenced_and_html_comments(text: str) -> str:
    """Return visible Markdown with fenced/indented code blocks, raw HTML blocks (types 1/3/4/5), and HTML comments replaced by empty placeholders (1:1 lines)."""
    return "\n".join(_lex_markdown_lines(text, keep_fences=False))


def _extract_progress_section_lines(text: str) -> list[str]:
    """Locate the UNIQUE visible `##`/`### 进度回写` section (supporting optional space & suffix) and return its body lines."""
    try:
        visible_lines = _lex_markdown_lines(
            text,
            keep_fences=False,
            fail_on_comment_fence_ambiguity=True,
        )
    except _MarkdownCommentFenceAmbiguityError as exc:
        raise SystemExit(
            f"[BLOCKED] G2 任务卡 Markdown 存在跨代码围栏的 HTML 注释歧义（{exc}），拒绝派发。"
        )

    status_code, section_lines, heading_count, sec_level = _locate_unique_progress_section(visible_lines)
    if status_code == "missing":
        raise SystemExit("[BLOCKED] G2 任务卡缺少可见的「## 进度回写」章节，拒绝派发。")
    if status_code == "duplicate":
        raise SystemExit(
            f"[BLOCKED] G2 任务卡存在 {heading_count} 个可见的「进度回写」标题（含重复或嵌套同名标题），存在二义性，拒绝派发。"
        )
    if status_code == "invalid_level":
        raise SystemExit(
            f"[BLOCKED] G2 「进度回写」标题层级非法（level={sec_level}，仅允许 ## 或 ###），拒绝派发。"
        )
    return section_lines


def extract_progress_status(text: str) -> str:
    """Strictly extract the UNIQUE top-level (zero-indentation) status line ONLY inside visible `进度回写`."""
    section_lines = _extract_progress_section_lines(text)
    status_matches: list[str] = []
    for raw_line in section_lines:
        m_st = re.match(r"^(?:[-*][ \t]+)?\*{0,2}状态\*{0,2}[：:]\*{0,2}[ \t]*(.*)$", raw_line)
        if m_st:
            status_matches.append(m_st.group(1).strip(" \t"))

    if len(status_matches) == 0:
        raise SystemExit("[BLOCKED] G2 「进度回写」章节缺少顶格状态行（- 状态： / * 状态： / 状态：），拒绝派发。")
    if len(status_matches) > 1:
        raise SystemExit(
            f"[BLOCKED] G2 「进度回写」章节存在多行顶格状态定义（共 {len(status_matches)} 行），存在二义性，拒绝派发。"
        )
    status = status_matches[0]
    if not status:
        raise SystemExit("[BLOCKED] G2 「进度回写」章节的顶格状态行为空（禁止跨行补值），拒绝派发。")
    return status


def extract_exec_prompt(text: str, card_name: str) -> str:
    """Locate `## 📋 执行方…提示词` ONLY in visible Markdown (ignoring fences & HTML comments), then extract body."""
    try:
        visible_lines = _lex_markdown_lines(
            text,
            keep_fences=False,
            fail_on_comment_fence_ambiguity=True,
        )
        no_comment_lines = _lex_markdown_lines(
            text,
            keep_fences=True,
            fail_on_comment_fence_ambiguity=True,
        )
    except _MarkdownCommentFenceAmbiguityError as exc:
        raise SystemExit(
            f"[BLOCKED] G2 任务卡 Markdown 存在跨代码围栏的 HTML 注释歧义（{exc}），拒绝派发。"
        )

    start_idx: int | None = None
    for i, vline in enumerate(visible_lines):
        if re.match(r"^##(?!#)[ \t]*📋[ \t]*执行方[^\r\n]*提示词", vline):
            start_idx = i
            break
    if start_idx is None:
        raise SystemExit(f"[BLOCKED] 任务卡 {card_name} 缺少「## 📋 执行方…提示词」段落。")

    end_idx = len(visible_lines)
    for j in range(start_idx + 1, len(visible_lines)):
        if re.match(r"^#{1,2}(?!#)[ \t]*[^\s#]", visible_lines[j]):
            end_idx = j
            break

    block = "\n".join(no_comment_lines[start_idx + 1 : end_idx])
    fence = re.search(r"(`{3,4}|~{3,4})[^\r\n]*\r?\n(.*?)\r?\n\1", block, flags=re.DOTALL)
    exec_prompt = fence.group(2).strip() if fence else block.strip()
    if not exec_prompt:
        raise SystemExit(f"[BLOCKED] 任务卡 {card_name} 执行方提示词为空。")
    return exec_prompt


def validate_card_dispatchable(card_path: Path, *, allow_rework: bool = False) -> tuple[str, str, str]:
    """Validate G2: unique visible progress-section status must be ⬜可派 (or 🔵待收口/🟡待复核/⛔退回/⬜可派 when allow_rework=True) and prompt must exist."""
    text = card_path.read_text(encoding="utf-8", errors="replace")
    status = extract_progress_status(text)
    status_clean = status.strip().strip("`*")
    if allow_rework:
        matches_reworkable = bool(
            re.match(
                r"^(?:⬜\s*可派|🟡\s*待复核|🔵\s*待收口|⛔\s*退回)(?:\s*(?:[（(][^）)]*[）)]|—.*|–.*|-.*))?$",
                status_clean,
            )
        )
        has_other = any(tok in status_clean for tok in DISALLOW_REWORK_STATUS_MARKERS)
        has_negation = any(
            neg in status_clean
            for neg in (
                "不是可派", "非可派", "不可派", "不可返修",
                "不是待收口", "非待收口", "不是待复核", "非待复核",
                "不是退回", "非退回",
            )
        )
        if not matches_reworkable or has_other or has_negation:
            raise SystemExit(
                f"[BLOCKED] G2 返修状态门控失败：当前状态为 {status!r}，返修仅允许「🔵待收口 / 🟡待复核 / ⛔退回 / ⬜可派」任务卡。"
            )
    else:
        matches_dispatchable = bool(
            re.match(r"^⬜\s*可派(?:\s*(?:[（(][^）)]*[）)]|—.*|–.*|-.*))?$", status_clean)
        )
        has_other = any(tok in status_clean for tok in DISALLOW_STATUS_MARKERS)
        has_negation = any(neg in status_clean for neg in ("不是可派", "非可派", "不可派"))
        if not matches_dispatchable or has_other or has_negation:
            raise SystemExit(
                f"[BLOCKED] G2 卡面状态门控失败：当前状态为 {status!r}，仅允许「⬜可派」任务卡派发执行方。"
            )

    exec_prompt = extract_exec_prompt(text, card_path.name)

    exec_prompt_sha = hashlib.sha256(exec_prompt.encode("utf-8")).hexdigest()
    return status, exec_prompt, exec_prompt_sha


def check_capability_and_route(
    mirasim_cmd: list[str],
    port: int,
    agent: str | None,
    model: str | None,
    route: str | None,
    assistant: str | None,
) -> tuple[str, dict[str, Any]]:
    """Validate G3: agent installed, model in catalog, route not refused by ownOnly/relay."""
    rc, agents_data, out, err = run_mirasim_json(mirasim_cmd, port, ["agents"])
    if rc != 0 or not isinstance(agents_data, dict):
        raise SystemExit(
            f"[BLOCKED] G3 宿主能力预检失败（无法查询 agents，rc={rc}）：{err or out}"
        )

    resolved_agent = agent or str(agents_data.get("defaultAgent") or "").strip()
    if not resolved_agent and not assistant:
        raise SystemExit("[BLOCKED] G3 未指定 --agent 且宿主未返回 defaultAgent。")

    if resolved_agent:
        agent_list = agents_data.get("agents") or []
        matched = None
        for item in agent_list:
            if isinstance(item, dict) and str(item.get("id", "")).lower() == resolved_agent.lower():
                matched = item
                break
        if matched is None:
            raise SystemExit(f"[BLOCKED] G3 agent={resolved_agent!r} 不在宿主 agents 列表中。")
        if matched.get("installed") is False:
            raise SystemExit(f"[BLOCKED] G3 agent={resolved_agent!r} 未安装（installed=false）。")

    catalog_info: dict[str, Any] = {}
    if model and resolved_agent:
        rc_c, cat_data, out_c, err_c = run_mirasim_json(
            mirasim_cmd, port, ["catalog", "--agent", resolved_agent]
        )
        if rc_c != 0 or not isinstance(cat_data, dict):
            raise SystemExit(
                f"[BLOCKED] G3 无法获取 agent={resolved_agent} 的 catalog（rc={rc_c}）：{err_c or out_c}"
            )
        models = cat_data.get("models") or []
        valid_ids = {
            str(m.get("id", "")).strip()
            for m in models
            if isinstance(m, dict) and m.get("id")
        }
        valid_labels = {
            str(m.get("label", "")).strip()
            for m in models
            if isinstance(m, dict) and m.get("label")
        }
        if model not in valid_ids and model not in valid_labels:
            raise SystemExit(
                f"[BLOCKED] G3 模型 {model!r} 不在 agent={resolved_agent} 的 catalog 中。"
            )
        own_only_models = set(cat_data.get("ownOnlyModels") or [])
        if route and route.lower() in ("platform", "cloud") and model in own_only_models:
            raise SystemExit(
                f"[BLOCKED] G3 模型 {model!r} 属于 ownOnlyModels，禁止走 {route!r} 平台路由。"
            )
        catalog_info = {"models_count": len(models), "model_verified": True}

    rc_r, relay_data, out_r, err_r = run_mirasim_json(mirasim_cmd, port, ["relay"])
    relay_info: dict[str, Any] = {}
    if rc_r == 0 and isinstance(relay_data, dict):
        relay_mode = relay_data.get("mode")
        relay_enabled = relay_data.get("enabled")
        refused_map = relay_data.get("relayOnlyRefused") or {}
        agent_refused = refused_map.get(resolved_agent) if isinstance(refused_map, dict) else None
        if route and route.lower() in ("platform", "cloud"):
            if (
                relay_enabled is False
                or relay_mode == "local"
                or (isinstance(agent_refused, dict) and (agent_refused.get("now") or agent_refused.get("ownOnly")))
            ):
                raise SystemExit(
                    f"[BLOCKED] G3 路由门控拦截：当前宿主机为 local/ownOnly（agent={resolved_agent}），"
                    f"禁止传 --route {route}。"
                )
        relay_info = {
            "mode": relay_mode,
            "enabled": relay_enabled,
            "ownOnly": bool(isinstance(agent_refused, dict) and agent_refused.get("ownOnly")),
        }
    elif route and route.lower() in ("platform", "cloud"):
        raise SystemExit(f"[BLOCKED] G3 请求了平台路由但无法查询 relay 状态（rc={rc_r}）：{err_r or out_r}")

    return resolved_agent, {"agent": resolved_agent, "catalog": catalog_info, "relay": relay_info}


def check_git_worktree_gate(ws: Path, worktree: bool, branch: str | None, allow_dirty: bool) -> dict[str, Any]:
    """Validate G4: block --worktree / --branch on non-Git workspaces."""
    if not worktree and not branch:
        return {"requested": False, "is_git": None}

    git_bin = shutil.which("git")
    if not git_bin:
        raise SystemExit("[BLOCKED] G4 未检测到 git 命令，无法启用 --worktree/--branch。")

    proc = subprocess.run(
        [git_bin, "rev-parse", "--is-inside-work-tree"],
        cwd=str(ws),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0 or proc.stdout.strip().lower() != "true":
        raise SystemExit(
            f"[BLOCKED] G4 非 Git 工作区（{ws}）严禁启用 --worktree 或 --branch。"
        )

    st = subprocess.run(
        [git_bin, "status", "--porcelain"],
        cwd=str(ws),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    dirty = bool(st.stdout.strip())
    if worktree and dirty and not allow_dirty:
        raise SystemExit(
            "[BLOCKED] G4 Git 工作区存在未提交改动（dirty），默认禁止 --worktree（如确需忽略请显式传 --allow-dirty-worktree）。"
        )
    return {"requested": True, "is_git": True, "dirty": dirty}


def compute_keys(
    card_path: Path,
    exec_prompt_sha: str,
    agent: str,
    model: str | None,
    effort: str | None,
    assistant: str | None,
    round_num: int,
    route: str | None = None,
    worktree: bool = False,
    branch: str | None = None,
    swarm: bool = False,
    swarm_models: list[str] | None = None,
) -> tuple[str, str]:
    resolved_card = canonical_path(card_path)
    card_key = hashlib.sha256(resolved_card.encode("utf-8")).hexdigest()[:16]
    raw_fp = (
        f"{resolved_card}|{exec_prompt_sha}|{agent}|{model or ''}|"
        f"{effort or ''}|{assistant or ''}|{round_num}|"
        f"{route or ''}|{int(bool(worktree))}|{branch or ''}"
    )
    if swarm:
        models_part = ",".join(swarm_models or [])
        raw_fp += f"|swarm=1|{models_part}"
    fp = hashlib.sha256(raw_fp.encode("utf-8")).hexdigest()[:16]
    return card_key, fp


def acquire_excl_lock(lock_path: Path, payload: dict[str, Any]) -> None:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(str(lock_path), flags, 0o600)
    except FileExistsError:
        existing = ""
        try:
            existing = lock_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            pass
        raise FileExistsError(f"{lock_path} ({existing or 'locked'})")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    except Exception:
        try:
            lock_path.unlink()
        except OSError:
            pass
        raise


def remove_lock_if_matches(lock_path: Path, expected_fp: str | None = None, expected_pid: int | None = None) -> bool:
    if not lock_path.exists():
        return False
    try:
        meta = json.loads(lock_path.read_text(encoding="utf-8"))
    except Exception:
        meta = {}
    if isinstance(meta, dict):
        if expected_fp is not None and meta.get("fp") not in (None, expected_fp):
            return False
        if expected_pid is not None and meta.get("pid") not in (None, expected_pid):
            return False
    return _unlink_with_retry(lock_path)


def build_dispatch_prompt(
    ws: Path,
    card_path: Path,
    rel_card: str,
    card_id: str,
    client_ref: str,
    agent: str,
    model: str | None,
    effort: str | None,
    swarm: bool = False,
    swarm_models: list[str] | None = None,
    rework: bool = False,
    round_num: int = 1,
    parent_fp: str | None = None,
    review_report: str | None = None,
    rework_note: str | None = None,
) -> str:
    ident_parts = [f"agent={agent}"]
    if model:
        ident_parts.append(f"model={model}")
    if effort:
        ident_parts.append(f"effort={effort}")
    ident = ", ".join(ident_parts)

    rework_block = ""
    if rework:
        lines = [f"\n\n【第 {round_num} 轮全新干净窗口定向返修指令】"]
        if parent_fp:
            lines.append(f"- 上一轮派发指纹：{parent_fp}")
        if review_report:
            lines.append(f"- 依据独立复核报告：{review_report}（请先通读该报告全文逐项核对阻断项）")
        if rework_note:
            if "\n" in rework_note:
                lines.append(f"- 本轮返修摘要：\n{rework_note}")
            else:
                lines.append(f"- 本轮返修摘要：{rework_note}")
        lines.append(
            "- 要求：本窗为零上下文全新返修窗口，请直接基于磁盘最新代码/产物与复核报告定点修净，"
            "避免重复走弯路；修完后重跑全套门禁与 check_handoff.py，更新卡面与 STATUS.md 后交回主控。"
        )
        rework_block = "\n".join(lines)

    if swarm:
        if swarm_models:
            whitelist_line = (
                f"子代理模型约束：[{', '.join(swarm_models)}]（须在指定模型集合内按需择优）\n"
            )
        else:
            whitelist_line = (
                "子代理选择策略：允许协调者根据任务复杂度与子任务性质，自主决定是否拆分 worker、"
                "分工角色及从当前宿主 /swarm 可用模型池中选择合适的子代理模型（简单或强耦合任务可直接完成，不必硬拆；"
                "若跨家族选用子代理，须为后续外部独立复核预留异家族空间）。\n"
            )
        return (
            f"/swarm [dispatch_ref:{client_ref}]\n"
            f"任务卡路径：{card_path}（相对路径：{rel_card}）\n"
            f"工作区：{ws}\n"
            f"锁定执行身份：{ident}（/swarm 协同模式）\n"
            f"{whitelist_line}\n"
            f"请作为【{card_id}】独立执行方，先读取工作区 AGENTS.md、协作规矩及上述任务卡全文，"
            f"严格按卡面「## 📋 执行方派发提示词」与 🔒 硬约束完成任务并自检交回。"
            f"{rework_block}\n"
            f"/swarm 协同纪律：① Git 仓库并行写优先使用 workspace:\"share\"/\"branch\"，非 Git 工作区仅做只读并行或文件互不相交写入，"
            f"STATUS.md 与任务卡「进度回写」由协调者单点独占写入；"
            f"② kill worker 前必须落盘脱敏 swarm(action=\"status\") JSON 快照并在卡面执行方行如实登记全部参与模型与家族集合；"
            f"③ Swarm 内部 verifier 仅作执行侧自检，绝不替代外部冷读跨家族独立复核。"
        )
    return (
        f"[dispatch_ref:{client_ref}]\n"
        f"任务卡路径：{card_path}（相对路径：{rel_card}）\n"
        f"工作区：{ws}\n"
        f"锁定执行身份：{ident}\n\n"
        f"请作为【{card_id}】独立执行方，先读取工作区 AGENTS.md、协作规矩及上述任务卡全文，"
        f"严格按卡面「## 📋 执行方派发提示词」与 🔒 硬约束完成任务并自检交回。"
        f"{rework_block}"
    )


def handle_dry_run(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    if not args.workspace or not args.card:
        raise SystemExit("[ERROR] --dry-run 需要 --workspace 与 --card 参数。")
    ws = display_path(args.workspace, expand_unc=args.expand_unc)
    if not ws.is_dir():
        raise SystemExit(f"[ERROR] 工作区目录不存在：{ws}")

    rework_enabled = bool(args.rework)
    if not rework_enabled and args.parent_fp is not None:
        return _emit_blocked(
            "REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL",
            "[BLOCKED] G1-REWORK 首派禁止携带 --parent-fp（仅 --rework / --auto-rework / --grant-rework 允许指定父派发指纹）。",
            parent_fp=args.parent_fp,
        )

    max_rework_rounds = parse_max_rework_rounds(args.max_rework_rounds)
    rework_until = parse_rework_until(args.rework_until)

    card_path = find_card(ws, args.card)
    status, _exec_prompt, exec_prompt_sha = validate_card_dispatchable(card_path, allow_rework=rework_enabled)

    ws_canon = norm_canonical_path(ws)
    card_path_canon = norm_canonical_path(card_path)
    expected_card_key = hashlib.sha256(canonical_path(card_path).encode("utf-8")).hexdigest()[:16]

    clean_parent_fp: str | None = None
    if rework_enabled and args.parent_fp is not None:
        clean_parent_fp = args.parent_fp.strip()
        if not clean_parent_fp:
            return _emit_blocked(
                "REWORK_INVALID_PARENT_FP",
                "[BLOCKED] G1-REWORK --parent-fp 不能为空字符串。",
            )
        try:
            ledger_records = load_ledger(paths["ledger"])["records"]
            validate_rework_chain(
                ledger_records,
                clean_parent_fp,
                expected_ws_canon=ws_canon,
                expected_card_key=expected_card_key,
                expected_card_id=args.card,
                expected_card_path_canon=card_path_canon,
            )
        except DispatchBlockedError as exc:
            return _emit_blocked(exc.action, exc.message, **exc.extra)

    if rework_enabled and not args.round_explicit:
        max_existing_round = 1
        ledger_records = load_ledger(paths["ledger"])["records"]
        for rec in ledger_records.values():
            if not isinstance(rec, dict):
                continue
            if rec.get("status") not in ("success", "pending", "superseded"):
                continue
            ok_scope, _, _ = _record_matches_target_scope(
                rec,
                expected_ws_canon=ws_canon,
                expected_card_key=expected_card_key,
                expected_card_id=args.card,
                expected_card_path_canon=card_path_canon,
            )
            if ok_scope:
                max_existing_round = max(max_existing_round, int(rec.get("round", 1)))
        args.round = max(2, max_existing_round + 1)
    if rework_enabled and int(args.round) < 2:
        raise SystemExit("[BLOCKED] --rework 返修轮次 --round 必须 >= 2。")

    mirasim_cmd = resolve_mirasim_cmd(args.mirasim_cmd)
    resolved_agent, cap_info = check_capability_and_route(
        mirasim_cmd, args.port, args.agent, args.model, args.route, args.assistant
    )
    if args.swarm_models is not None and not args.swarm:
        raise SystemExit("[BLOCKED] --swarm-models 仅可与 --swarm 同时使用。")
    swarm_enabled = bool(args.swarm)
    swarm_models: list[str] | None = None
    if swarm_enabled:
        if resolved_agent != "antigravity":
            raise SystemExit(
                f"[BLOCKED] --swarm 仅支持 antigravity 智能体，当前解析为 {resolved_agent}。"
            )
        swarm_models = parse_swarm_models(args.swarm_models)
    git_info = check_git_worktree_gate(ws, args.worktree, args.branch, args.allow_dirty_worktree)

    review_report = args.review_report.strip() if args.review_report and args.review_report.strip() else None
    rework_note = args.rework_note.strip() if args.rework_note and args.rework_note.strip() else None
    rework_note_auto_extracted = False
    if rework_enabled and review_report and not rework_note:
        extracted = extract_review_report_issues(review_report, ws)
        if extracted:
            rework_note = extracted
            rework_note_auto_extracted = True

    card_key, fp = compute_keys(
        card_path,
        exec_prompt_sha,
        resolved_agent,
        args.model,
        args.effort,
        args.assistant,
        args.round,
        route=args.route,
        worktree=bool(args.worktree),
        branch=args.branch,
        swarm=swarm_enabled,
        swarm_models=swarm_models,
    )

    nonce = secrets.token_hex(16)  # 128-bit cryptographic one-time nonce
    now = utc_now()
    issued_iso = now.isoformat()
    expires = now + timedelta(seconds=args.ttl)

    contract: dict[str, Any] = {
        "nonce": nonce,
        "fp": fp,
        "card_key": card_key,
        "card_id": args.card,
        "card_path": str(card_path),
        "card_path_canonical": canonical_path(card_path),
        "exec_prompt_sha": exec_prompt_sha,
        "workspace": str(ws),
        "workspace_canonical": canonical_path(ws),
        "agent": resolved_agent,
        "model": args.model,
        "effort": args.effort,
        "route": args.route,
        "assistant": args.assistant,
        "worktree": bool(args.worktree),
        "branch": args.branch,
        "mode": args.mode,
        "round": int(args.round),
        "issued_at": issued_iso,
        "created_at": issued_iso,
        "expires_at": expires.isoformat(),
        "used": False,
        "used_at": None,
    }
    if swarm_enabled:
        contract["swarm"] = True
        if swarm_models is not None:
            contract["swarm_models"] = swarm_models
    if rework_enabled:
        contract["rework"] = True
    if clean_parent_fp:
        contract["parent_fp"] = clean_parent_fp
    if max_rework_rounds is not None:
        contract["max_rework_rounds"] = max_rework_rounds
    if rework_until is not None:
        contract["rework_until"] = rework_until
    if review_report:
        contract["review_report"] = review_report
    if rework_note:
        contract["rework_note"] = rework_note

    hmac_key = get_or_create_hmac_key(paths["hmac_key"])
    contract_sha256, contract_hmac = compute_contract_integrity(contract, hmac_key)
    contract["contract_sha256"] = contract_sha256
    contract["contract_hmac"] = contract_hmac

    conf_path = paths["confirmations"] / f"{nonce}.json"
    atomic_write_json(conf_path, contract)

    print(json.dumps({
        "ok": True,
        "action": "DRY_RUN_CONFIRMATION_CREATED",
        "nonce": nonce,
        "issued_at": issued_iso,
        "expires_at": expires.isoformat(),
        "ttl_seconds": args.ttl,
        "confirmation_file": str(conf_path),
        "contract_sha256": contract_sha256,
        "fp": fp,
        "card_key": card_key,
        "card_status": status,
        "rework_policy": {
            "max_rework_rounds": max_rework_rounds,
            "rework_until": rework_until,
            "auto_rework_authorized": bool(max_rework_rounds is not None or rework_until is not None),
            "rework_note_auto_extracted": rework_note_auto_extracted,
        },
        "capability": cap_info,
        "git_gate": git_info,
        "contract": contract,
        "next_step": (
            f"请向用户展示以上摘要并等待显式确认后，运行："
            f"dispatch_executor.py --workspace \"{ws}\" --card {args.card} --confirm-nonce {nonce}"
        ),
    }, ensure_ascii=False, indent=2))
    return 0


def consume_nonce_atomically(
    paths: dict[str, Path],
    nonce: str,
    args: argparse.Namespace,
) -> dict[str, Any]:
    """G1: validate 128-bit nonce, full contract SHA+HMAC integrity, expiry, and atomically mark used=true."""
    if not NONCE_RE.match(nonce):
        raise SystemExit("[BLOCKED] G1 无效确认令牌格式（必须为 32 位小写十六进制 128-bit nonce）。")

    conf_path = paths["confirmations"] / f"{nonce}.json"
    if not conf_path.is_file():
        raise SystemExit(f"[BLOCKED] G1 确认令牌不存在：{nonce}")

    try:
        contract = json.loads(conf_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"[BLOCKED] G1 确认令牌文件损坏：{exc}") from exc

    if not isinstance(contract, dict) or contract.get("nonce") != nonce:
        raise SystemExit("[BLOCKED] G1 确认令牌内容与文件名不匹配（疑似篡改）。")

    if contract.get("used") is True:
        raise SystemExit("[BLOCKED] G1 确认令牌已核销（used=true），禁止二次重放。")

    # Full-contract key schema & cryptographic integrity (SHA-256 + HMAC-SHA256)
    missing_fields = [k for k in CONTRACT_SIGNED_FIELDS if k not in contract]
    if missing_fields:
        raise SystemExit(
            f"[BLOCKED] G1 确认合同缺少受保护字段 {missing_fields}（疑似损坏或篡改），拒绝核销。"
        )
    extra_fields = sorted(set(contract.keys()) - CONTRACT_ALLOWED_KEYS)
    if extra_fields:
        raise SystemExit(
            f"[BLOCKED] G1 确认合同包含未受保护的未知字段 {extra_fields}（疑似篡改），拒绝核销。"
        )

    stored_sha = contract.get("contract_sha256")
    stored_hmac = contract.get("contract_hmac")
    if (
        not isinstance(stored_sha, str)
        or not HEX64_RE.match(stored_sha)
        or not isinstance(stored_hmac, str)
        or not HEX64_RE.match(stored_hmac)
    ):
        raise SystemExit(
            "[BLOCKED] G1 确认合同缺少有效的 contract_sha256 或 contract_hmac 签名（疑似篡改），拒绝核销。"
        )

    hmac_key = load_hmac_key_readonly(paths["hmac_key"])
    expected_sha, expected_hmac = compute_contract_integrity(contract, hmac_key)
    if not (
        hmac.compare_digest(expected_sha, stored_sha)
        and hmac.compare_digest(expected_hmac, stored_hmac)
    ):
        raise SystemExit(
            "[BLOCKED] G1 确认合同完整性校验失败（contract_sha256 / contract_hmac 不匹配，疑似字段被篡改），拒绝核销。"
        )

    issued_dt = parse_iso(contract.get("issued_at"))
    if issued_dt is None or contract.get("issued_at") != contract.get("created_at"):
        raise SystemExit("[BLOCKED] G1 确认合同签发时间字段异常（疑似篡改），拒绝核销。")

    exp = parse_iso(contract.get("expires_at"))
    if exp is None or utc_now() >= exp:
        raise SystemExit(f"[BLOCKED] G1 确认令牌已过期（expires_at={contract.get('expires_at')}），请重新 --dry-run。")

    # Validate caller arguments against persisted contract (catch CLI mismatch)
    if args.workspace:
        expected_ws_canon = norm_canonical_path(contract.get("workspace_canonical") or contract["workspace"])
        if norm_canonical_path(args.workspace) != expected_ws_canon:
            raise SystemExit("[BLOCKED] G1 --workspace 与确认摘要不一致。")
    if args.card and args.card.lower() != str(contract["card_id"]).lower():
        raise SystemExit("[BLOCKED] G1 --card 与确认摘要不一致。")
    if args.agent is not None and args.agent != contract.get("agent"):
        raise SystemExit("[BLOCKED] G1 --agent 与确认摘要不一致。")
    if args.model is not None and args.model != contract.get("model"):
        raise SystemExit("[BLOCKED] G1 --model 与确认摘要不一致。")
    if args.effort is not None and args.effort != contract.get("effort"):
        raise SystemExit("[BLOCKED] G1 --effort 与确认摘要不一致。")
    if args.route is not None and args.route != contract.get("route"):
        raise SystemExit("[BLOCKED] G1 --route 与确认摘要不一致。")
    if args.assistant is not None and args.assistant != contract.get("assistant"):
        raise SystemExit("[BLOCKED] G1 --assistant 与确认摘要不一致。")
    if args.branch is not None and args.branch != contract.get("branch"):
        raise SystemExit("[BLOCKED] G1 --branch 与确认摘要不一致。")
    if args.worktree and not contract.get("worktree"):
        raise SystemExit("[BLOCKED] G1 --worktree 与确认摘要不一致。")
    if args.mode is not None and contract.get("mode") is not None and args.mode != contract.get("mode"):
        raise SystemExit("[BLOCKED] G1 --mode 与确认摘要不一致。")
    if args.round_explicit and int(args.round) != int(contract.get("round", 1)):
        raise SystemExit("[BLOCKED] G1 --round 与确认摘要不一致。")
    if args.swarm and not contract.get("swarm"):
        raise SystemExit("[BLOCKED] G1 --swarm 与确认摘要不一致（干跑未授权 --swarm）。")
    if args.swarm_models is not None:
        if not contract.get("swarm"):
            raise SystemExit("[BLOCKED] G1 --swarm-models 与确认摘要不一致（干跑未授权 --swarm）。")
        if parse_swarm_models(args.swarm_models) != contract.get("swarm_models"):
            raise SystemExit("[BLOCKED] G1 --swarm-models 与确认摘要不一致。")
    if args.rework and not contract.get("rework"):
        raise SystemExit("[BLOCKED] G1 --rework 与确认摘要不一致。")
    if not contract.get("rework") and (contract.get("parent_fp") is not None or args.parent_fp is not None):
        raise DispatchBlockedError(
            "REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL",
            "[BLOCKED] G1-REWORK 首派确认合同及确认参数禁止携带 --parent-fp。",
            parent_fp=args.parent_fp if args.parent_fp is not None else contract.get("parent_fp"),
        )
    if args.parent_fp is not None:
        if contract.get("parent_fp") is None or args.parent_fp.strip() != str(contract.get("parent_fp")).strip():
            raise SystemExit("[BLOCKED] G1 --parent-fp 与确认摘要不一致。")
    if args.max_rework_rounds is not None and parse_max_rework_rounds(args.max_rework_rounds) != contract.get("max_rework_rounds"):
        raise SystemExit("[BLOCKED] G1 --max-rework-rounds 与确认摘要不一致。")
    if args.rework_until is not None and parse_rework_until(args.rework_until) != contract.get("rework_until"):
        raise SystemExit("[BLOCKED] G1 --rework-until 与确认摘要不一致。")
    if args.review_report is not None and args.review_report.strip() != (contract.get("review_report") or ""):
        raise SystemExit("[BLOCKED] G1 --review-report 与确认摘要不一致。")
    if args.rework_note is not None and args.rework_note.strip() != (contract.get("rework_note") or ""):
        raise SystemExit("[BLOCKED] G1 --rework-note 与确认摘要不一致。")

    # Re-verify live card path & execution prompt SHA (catch card tampering after dry-run)
    ws = display_path(contract["workspace"], expand_unc=args.expand_unc)
    card_path = find_card(ws, contract["card_id"])
    expected_card_canon = norm_canonical_path(contract.get("card_path_canonical") or contract["card_path"])
    if norm_canonical_path(card_path) != expected_card_canon:
        raise SystemExit("[BLOCKED] G1 任务卡路径已变更，请重新 --dry-run。")
    _status, _prompt, live_prompt_sha = validate_card_dispatchable(
        card_path, allow_rework=bool(contract.get("rework"))
    )
    if live_prompt_sha != contract["exec_prompt_sha"]:
        raise SystemExit(
            "[BLOCKED] G1 任务卡执行提示词指纹已变更（干跑后被修改），拒绝核销，请重新 --dry-run 确认。"
        )
    live_card_key, live_fp = compute_keys(
        card_path,
        live_prompt_sha,
        str(contract.get("agent") or ""),
        contract.get("model"),
        contract.get("effort"),
        contract.get("assistant"),
        int(contract.get("round", 1)),
        route=contract.get("route"),
        worktree=bool(contract.get("worktree")),
        branch=contract.get("branch"),
        swarm=bool(contract.get("swarm")),
        swarm_models=contract.get("swarm_models"),
    )
    if live_card_key != contract.get("card_key") or live_fp != contract.get("fp"):
        raise SystemExit(
            "[BLOCKED] G1 确认摘要哈希校验失败（疑似摘要文件字段被篡改），拒绝核销。"
        )

    # Validate full rework authorization chain BEFORE consuming the nonce
    if contract.get("rework") and contract.get("parent_fp") is not None:
        raw_pfp = contract.get("parent_fp")
        if not isinstance(raw_pfp, str) or not raw_pfp.strip():
            raise DispatchBlockedError(
                "REWORK_INVALID_PARENT_FP",
                "[BLOCKED] G1-REWORK 确认合同中的 parent_fp 非法或为空。",
            )
        ledger_records = load_ledger(paths["ledger"])["records"]
        validate_rework_chain(
            ledger_records,
            raw_pfp.strip(),
            expected_ws_canon=norm_canonical_path(ws),
            expected_card_key=live_card_key,
            expected_card_id=str(contract["card_id"]),
            expected_card_path_canon=norm_canonical_path(card_path),
        )

    # Atomic single-use claim lock prevents concurrent replay of the same nonce
    claim_lock = paths["confirmations"] / f"{nonce}.used.lock"
    try:
        acquire_excl_lock(claim_lock, {"nonce": nonce, "pid": os.getpid(), "claimed_at": utc_now_iso()})
    except FileExistsError:
        raise SystemExit("[BLOCKED] G1 确认令牌已被并发核销，禁止重放。")

    contract["used"] = True
    contract["used_at"] = utc_now_iso()
    atomic_write_json(conf_path, contract)
    return contract


def _execute_dispatch_locked(
    args: argparse.Namespace,
    paths: dict[str, Path],
    *,
    ws: Path,
    card_path: Path,
    card_id: str,
    exec_prompt_sha: str,
    agent: str,
    model: str | None,
    effort: str | None,
    route: str | None,
    assistant: str | None,
    worktree: bool,
    branch: str | None,
    swarm: bool,
    swarm_models: list[str] | None,
    round_num: int,
    fp: str,
    card_key: str,
    effective_mode: str,
    nonce: str | None,
    rework: bool = False,
    auto_rework: bool = False,
    parent_fp: str | None = None,
    root_fp: str | None = None,
    rework_index: int | None = None,
    max_rework_rounds: int | None = None,
    rework_until: str | None = None,
    review_report: str | None = None,
    rework_note: str | None = None,
) -> int:
    # Defense-in-depth: initial dispatch may NEVER carry parent_fp or inherit a foreign root_fp
    if not rework and (parent_fp is not None or (root_fp is not None and root_fp != fp)):
        return _emit_blocked(
            "REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL",
            "[BLOCKED] G1-REWORK 首派执行禁止携带 parent_fp 或继承外部 root_fp。",
            parent_fp=parent_fp,
            root_fp=root_fp,
        )

    # [G2] Re-check card status
    validate_card_dispatchable(card_path, allow_rework=rework)
    # [G3] Re-check host capability & route
    mirasim_cmd = resolve_mirasim_cmd(args.mirasim_cmd)
    check_capability_and_route(mirasim_cmd, args.port, agent, model, route, assistant)
    # [G4] Re-check Git worktree gate
    check_git_worktree_gate(ws, worktree, branch, args.allow_dirty_worktree)

    ws_canon = norm_canonical_path(ws)
    card_path_canon = norm_canonical_path(card_path)

    # [G5] Dual O_EXCL locks in strict order: card lock FIRST, dispatch fp lock SECOND
    is_mcp_lock = effective_mode == "mcp-lock"
    hold_ttl_sec = max(0, int(args.hold_ttl))
    pid = os.getpid()
    client_ref = f"dispatch-{card_id}-r{round_num}-{fp[:8]}-{secrets.token_hex(4)}"
    started_dt = utc_now()
    started_at = started_dt.isoformat()
    hold_expires_at = (
        (started_dt + timedelta(seconds=hold_ttl_sec)).isoformat() if is_mcp_lock else None
    )

    card_lock = paths["locks"] / f"card_{card_key}.lock"
    fp_lock = paths["locks"] / f"dispatch_{fp}.lock"

    card_lock_payload: dict[str, Any] = {
        "kind": "card",
        "card_key": card_key,
        "card_id": card_id,
        "card_path": str(card_path),
        "fp": fp,
        "pid": pid,
        "mode": effective_mode,
        "detached_hold": is_mcp_lock,
        "nonce": nonce,
        "rework": rework,
        "auto_rework": auto_rework,
        "client_ref": client_ref,
        "started_at": started_at,
    }
    fp_lock_payload: dict[str, Any] = {
        "kind": "dispatch",
        "fp": fp,
        "card_key": card_key,
        "card_id": card_id,
        "card_path": str(card_path),
        "pid": pid,
        "mode": effective_mode,
        "detached_hold": is_mcp_lock,
        "nonce": nonce,
        "rework": rework,
        "auto_rework": auto_rework,
        "client_ref": client_ref,
        "started_at": started_at,
    }
    if is_mcp_lock:
        card_lock_payload["hold_ttl_sec"] = hold_ttl_sec
        card_lock_payload["hold_expires_at"] = hold_expires_at
        fp_lock_payload["hold_ttl_sec"] = hold_ttl_sec
        fp_lock_payload["hold_expires_at"] = hold_expires_at

    try:
        acquire_excl_lock(card_lock, card_lock_payload)
    except FileExistsError as exc:
        raise SystemExit(
            f"[BLOCKED] G5 卡级互斥锁已被占用（同卡禁止并发或异模型双开）：{exc}；请先运行 --status 或 --reconcile。"
        )

    fp_lock_acquired = False
    keep_locks_for_mcp = False
    try:
        try:
            acquire_excl_lock(fp_lock, fp_lock_payload)
            fp_lock_acquired = True
        except FileExistsError as exc:
            raise SystemExit(
                f"[BLOCKED] G5 幂等键锁已存在（禁止并发重入）：{exc}；请先运行 --status 或 --reconcile。"
            )

        def _insert_pending(ledger: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
            records = ledger["records"]
            existing = records.get(fp)
            if isinstance(existing, dict):
                st = existing.get("status")
                if st == "pending":
                    return False, {"early": "ALREADY_PENDING", "record": existing}
                if st == "success":
                    return False, {"early": "ALREADY_DISPATCHED", "record": existing}

            eff_root_fp = fp
            eff_max_rework_rounds = max_rework_rounds
            eff_rework_until = rework_until
            eff_rework_index = rework_index

            if rework and parent_fp:
                _chain, verified_root_fp, root_rec = validate_rework_chain(
                    records,
                    parent_fp,
                    expected_ws_canon=ws_canon,
                    expected_card_key=card_key,
                    expected_card_id=card_id,
                    expected_card_path_canon=card_path_canon,
                )
                if root_fp is not None and root_fp != verified_root_fp:
                    raise DispatchBlockedError(
                        "REWORK_ROOT_MISMATCH",
                        f"[BLOCKED] G1-REWORK 传入 root_fp={root_fp!r} 与实走根记录 {verified_root_fp!r} 不一致。",
                        parent_fp=parent_fp,
                        root_fp=root_fp,
                        actual_root_fp=verified_root_fp,
                    )
                eff_root_fp = verified_root_fp
                if auto_rework:
                    # Re-verify root budget, deadline, and round cap under ledger transaction lock (no TOCTOU)
                    r_max, r_until = _resolve_root_rework_budget(root_rec)
                    if r_max is None and r_until is None:
                        raise DispatchBlockedError(
                            "REWORK_UNAUTHORIZED",
                            "[BLOCKED] G1-REWORK 未授予返修轮次上限（--max-rework-rounds）或规定截止时间（--rework-until），"
                            "禁止免确认自动开新返修窗；请先运行 --dry-run --rework 等待用户确认。",
                            parent_fp=parent_fp,
                            root_fp=verified_root_fp,
                        )
                    if r_until is not None:
                        until_dt = parse_iso(str(r_until))
                        if until_dt is None or utc_now() >= until_dt:
                            raise DispatchBlockedError(
                                "REWORK_DEADLINE_EXCEEDED",
                                f"[BLOCKED] G1-REWORK 已超过用户规定的返修截止时间（rework_until={r_until}），"
                                "禁止自动开新窗；请先运行 --dry-run --rework 等待用户确认。",
                                parent_fp=parent_fp,
                                root_fp=verified_root_fp,
                                rework_until=r_until,
                            )
                    parent_rec_locked = _chain[0][1]
                    max_ex, root_rd, rw_cnt = _count_root_rework_usage(
                        records,
                        expected_ws_canon=ws_canon,
                        expected_card_key=card_key,
                        expected_card_id=card_id,
                        expected_card_path_canon=card_path_canon,
                        verified_root_fp=verified_root_fp,
                        root_rec=root_rec,
                        parent_rec=parent_rec_locked,
                    )
                    if round_num <= max_ex:
                        raise DispatchBlockedError(
                            "REWORK_INVALID_ROUND",
                            f"[BLOCKED] G1-REWORK --round={round_num} 必须大于当前卡已执行最大轮次 {max_ex}。",
                            requested_round=round_num,
                            max_existing_round=max_ex,
                        )
                    eff_rework_index = max(round_num - root_rd, rw_cnt + 1)
                    if r_max is not None and eff_rework_index > r_max:
                        raise DispatchBlockedError(
                            "REWORK_ROUND_LIMIT_EXCEEDED",
                            f"[BLOCKED] G1-REWORK 已超出用户授权返修轮次上限（当前第 {eff_rework_index} 次返修 > 上限 {r_max} 次），"
                            "禁止自动开新窗；请先运行 --dry-run --rework 等待用户确认。",
                            rework_index=eff_rework_index,
                            max_rework_rounds=r_max,
                            root_fp=verified_root_fp,
                        )
                    eff_max_rework_rounds = r_max
                    eff_rework_until = r_until
                elif max_rework_rounds is not None or rework_until is not None:
                    # Human-confirmed rework carrying explicit updated rework policy -> persist onto verified root_rec
                    if max_rework_rounds is not None:
                        root_rec["max_rework_rounds"] = max_rework_rounds
                    if rework_until is not None:
                        root_rec["rework_until"] = rework_until
                    r_grants = list(root_rec.get("rework_grants") or [])
                    r_grants.append({
                        "granted_at": started_at,
                        "max_rework_rounds": max_rework_rounds,
                        "rework_until": rework_until,
                        "reason": f"confirmed rework dispatch nonce={nonce}",
                    })
                    root_rec["rework_grants"] = r_grants

            to_supersede: list[dict[str, Any]] = []
            for other_fp, rec in records.items():
                if other_fp == fp or not isinstance(rec, dict):
                    continue
                if rec.get("card_key") != card_key:
                    continue
                other_st = rec.get("status")
                if other_st == "pending":
                    raise SystemExit(
                        f"[BLOCKED] G5 同卡已有活跃 pending 派发记录（other_fp={other_fp}, "
                        f"agent={rec.get('agent')}, model={rec.get('model')}），禁止并发双开；"
                        f"请先运行 --status 或 --reconcile。"
                    )
                if other_st == "success":
                    if rework:
                        to_supersede.append(rec)
                    else:
                        raise SystemExit(
                            f"[BLOCKED] G5 同卡已有活跃派发记录（other_fp={other_fp}, status={other_st}, "
                            f"agent={rec.get('agent')}, model={rec.get('model')}），禁止同卡异模双开；"
                            f"如需返修请使用 --rework / --auto-rework，或先运行 --void {other_fp} --reason \"...\"。"
                        )

            for old_rec in to_supersede:
                old_rec["status"] = "superseded"
                old_rec["superseded_at"] = started_at
                old_rec["superseded_by"] = fp

            history = list(existing.get("history", [])) if isinstance(existing, dict) else []
            if isinstance(existing, dict) and existing.get("status") in ("failure", "voided", "superseded"):
                snap = {k: v for k, v in existing.items() if k != "history"}
                history.append(snap)

            new_rec: dict[str, Any] = {
                "fp": fp,
                "card_key": card_key,
                "card_id": card_id,
                "card_path": str(card_path),
                "card_path_canonical": canonical_path(card_path),
                "workspace": str(ws),
                "workspace_canonical": canonical_path(ws),
                "exec_prompt_sha": exec_prompt_sha,
                "agent": agent,
                "model": model,
                "effort": effort,
                "route": route,
                "assistant": assistant,
                "worktree": worktree,
                "branch": branch,
                "round": round_num,
                "nonce": nonce,
                "rework": rework,
                "auto_rework": auto_rework,
                "parent_fp": parent_fp if rework else None,
                "root_fp": eff_root_fp,
                "rework_index": eff_rework_index,
                "max_rework_rounds": eff_max_rework_rounds,
                "rework_until": eff_rework_until,
                "review_report": review_report,
                "rework_note": rework_note,
                "client_ref": client_ref,
                "pid": pid,
                "mode": effective_mode,
                "detached_hold": is_mcp_lock,
                "status": "pending",
                "sessionKey": None,
                "started_at": started_at,
                "history": history,
            }
            if is_mcp_lock:
                new_rec["hold_ttl_sec"] = hold_ttl_sec
                new_rec["hold_expires_at"] = hold_expires_at
            if swarm:
                new_rec["swarm"] = True
                new_rec["swarm_models"] = swarm_models
            records[fp] = new_rec
            return True, {"early": None, "record": new_rec}

        try:
            tx_res = update_ledger_atomic(paths["ledger"], _insert_pending)
        except DispatchBlockedError as exc:
            return _emit_blocked(exc.action, exc.message, **exc.extra)
        if tx_res["early"] == "ALREADY_PENDING":
            print(json.dumps({
                "ok": False,
                "action": "ALREADY_PENDING",
                "fp": fp,
                "record": tx_res["record"],
            }, ensure_ascii=False, indent=2))
            return 1
        if tx_res["early"] == "ALREADY_DISPATCHED":
            print(json.dumps({
                "ok": True,
                "action": "ALREADY_DISPATCHED",
                "fp": fp,
                "sessionKey": tx_res["record"].get("sessionKey"),
                "record": tx_res["record"],
            }, ensure_ascii=False, indent=2))
            return 0

        rel_card = _safe_rel_card(card_path, ws)
        short_prompt = build_dispatch_prompt(
            ws,
            card_path,
            rel_card,
            card_id,
            client_ref,
            agent,
            model,
            effort,
            swarm=swarm,
            swarm_models=swarm_models,
            rework=rework,
            round_num=round_num,
            parent_fp=parent_fp,
            review_report=review_report,
            rework_note=rework_note,
        )

        # [G6] MCP lock handoff mode
        if is_mcp_lock:
            keep_locks_for_mcp = True
            mcp_args: dict[str, Any] = {
                "sessionKey": None,
                "clientRef": client_ref,
                "workdir": str(ws),
                "agent": agent,
                "prompt": short_prompt,
            }
            if model:
                mcp_args["model"] = model
            if effort:
                mcp_args["effort"] = effort
            if route:
                mcp_args["route"] = route
            if assistant:
                mcp_args["assistant"] = assistant
            if worktree:
                mcp_args["newWorktree"] = {"branch": branch} if branch else {}
            if args.quiet == "true":
                mcp_args["quiet"] = True
            elif args.quiet == "false":
                mcp_args["quiet"] = False

            locked_rec = tx_res["record"]
            print(json.dumps({
                "ok": True,
                "action": "LOCKED_FOR_MCP",
                "fp": fp,
                "card_key": card_key,
                "round": round_num,
                "rework": rework,
                "auto_rework": auto_rework,
                "rework_index": locked_rec.get("rework_index"),
                "max_rework_rounds": locked_rec.get("max_rework_rounds"),
                "rework_until": locked_rec.get("rework_until"),
                "client_ref": client_ref,
                "detached_hold": True,
                "hold_ttl_sec": hold_ttl_sec,
                "hold_expires_at": hold_expires_at,
                "card_lock": str(card_lock),
                "fp_lock": str(fp_lock),
                "mcp_payload": {
                    "action": "call",
                    "atom": "prompt",
                    "args": mcp_args,
                },
                "commit_hint": f"dispatch_executor.py --commit --fp {fp} --session-key <KEY>",
                "fail_hint": f"dispatch_executor.py --fail --fp {fp} --error \"<REASON>\"",
            }, ensure_ascii=False, indent=2))
            return 0

        # [G6] CLI dispatch mode
        prompt_args = [
            "prompt",
            "--cwd",
            str(ws),
            "--agent",
            agent,
            "--timeout",
            str(args.timeout),
        ]
        if model:
            prompt_args.extend(["--model", model])
        if effort:
            prompt_args.extend(["--effort", effort])
        if route:
            prompt_args.extend(["--route", route])
        if assistant:
            prompt_args.extend(["--assistant", assistant])
        if branch:
            prompt_args.extend(["--branch", branch])
        if worktree:
            prompt_args.append("--worktree")
        if args.quiet == "true":
            prompt_args.append("--quiet")
        elif args.quiet == "false":
            prompt_args.extend(["--quiet", "false"])
        prompt_args.extend(["--text", short_prompt])

        rc, parsed, out, err = run_mirasim_json(mirasim_cmd, args.port, prompt_args)
        session_key = parsed.get("sessionKey") if isinstance(parsed, dict) else None
        interactions = parsed.get("interactions") if isinstance(parsed, dict) else None

        if rc == 0 and isinstance(session_key, str) and session_key.strip():
            clean_skey = session_key.strip()
            phase_val = parsed.get("phase")
            settled_val = parsed.get("settled")
            committed_at = utc_now_iso()

            def _mark_success(ledger: dict[str, Any]) -> tuple[bool, None]:
                rec = ledger["records"].get(fp)
                if not isinstance(rec, dict):
                    rec = dict(tx_res["record"])
                    ledger["records"][fp] = rec
                rec["status"] = "success"
                rec["sessionKey"] = clean_skey
                rec["phase"] = phase_val
                rec["settled"] = settled_val
                rec["committed_at"] = committed_at
                if interactions:
                    rec["pending_interactions"] = interactions
                return True, None

            update_ledger_atomic(paths["ledger"], _mark_success)

            locked_rec = tx_res["record"]
            result = {
                "ok": True,
                "action": "DISPATCHED",
                "fp": fp,
                "card_key": card_key,
                "round": round_num,
                "rework": rework,
                "auto_rework": auto_rework,
                "rework_index": locked_rec.get("rework_index"),
                "max_rework_rounds": locked_rec.get("max_rework_rounds"),
                "rework_until": locked_rec.get("rework_until"),
                "client_ref": client_ref,
                "sessionKey": clean_skey,
                "phase": phase_val,
                "settled": settled_val,
                "pending_interactions": interactions or [],
                "manual_action_note": (
                    "存在待人工确认的交互弹窗，脚本绝不自动放行，请在桌面窗口亲自确认。"
                    if interactions
                    else None
                ),
            }
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        # Explicit startup failure -> transition to failure, release locks, never touch card
        err_msg = (
            (parsed.get("error") if isinstance(parsed, dict) else None)
            or err
            or out
            or "missing sessionKey"
        )
        failed_at = utc_now_iso()

        def _mark_failure(ledger: dict[str, Any]) -> tuple[bool, None]:
            rec = ledger["records"].get(fp)
            if not isinstance(rec, dict):
                rec = dict(tx_res["record"])
                ledger["records"][fp] = rec
            rec["status"] = "failure"
            rec["error_code"] = rc
            rec["error_msg"] = err_msg
            rec["failed_at"] = failed_at
            return True, None

        update_ledger_atomic(paths["ledger"], _mark_failure)

        print(json.dumps({
            "ok": False,
            "action": "DISPATCH_FAILED",
            "fp": fp,
            "card_key": card_key,
            "error_code": rc,
            "error_msg": err_msg,
        }, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    finally:
        if not keep_locks_for_mcp:
            if fp_lock_acquired:
                remove_lock_if_matches(fp_lock, expected_fp=fp, expected_pid=pid)
            remove_lock_if_matches(card_lock, expected_fp=fp, expected_pid=pid)


def handle_confirm_dispatch(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    # [G1] Consume nonce atomically
    try:
        contract = consume_nonce_atomically(paths, args.confirm_nonce, args)
    except DispatchBlockedError as exc:
        return _emit_blocked(exc.action, exc.message, **exc.extra)

    ws = display_path(contract["workspace"], expand_unc=args.expand_unc)
    card_path = display_path(contract["card_path"], expand_unc=args.expand_unc)
    round_num = int(contract.get("round", 1))
    rework = bool(contract.get("rework"))
    parent_fp = contract.get("parent_fp")
    root_fp: str | None = None
    rework_index = (round_num - 1) if rework else None

    if not rework:
        if parent_fp is not None:
            return _emit_blocked(
                "REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL",
                "[BLOCKED] G1-REWORK 首派禁止携带 --parent-fp。",
                parent_fp=parent_fp,
            )
    elif parent_fp is not None:
        try:
            records = load_ledger(paths["ledger"])["records"]
            _chain, verified_root_fp, root_rec = validate_rework_chain(
                records,
                str(parent_fp).strip(),
                expected_ws_canon=norm_canonical_path(ws),
                expected_card_key=str(contract["card_key"]),
                expected_card_id=str(contract["card_id"]),
                expected_card_path_canon=norm_canonical_path(card_path),
            )
            root_fp = verified_root_fp
            rework_index = max(1, round_num - int(root_rec.get("round", 1)))
        except DispatchBlockedError as exc:
            return _emit_blocked(exc.action, exc.message, **exc.extra)

    review_report = contract.get("review_report")
    rework_note = contract.get("rework_note")
    if rework and review_report and not rework_note:
        rework_note = extract_review_report_issues(review_report, ws)

    return _execute_dispatch_locked(
        args,
        paths,
        ws=ws,
        card_path=card_path,
        card_id=str(contract["card_id"]),
        exec_prompt_sha=str(contract["exec_prompt_sha"]),
        agent=str(contract["agent"]),
        model=contract.get("model"),
        effort=contract.get("effort"),
        route=contract.get("route"),
        assistant=contract.get("assistant"),
        worktree=bool(contract.get("worktree")),
        branch=contract.get("branch"),
        swarm=bool(contract.get("swarm")),
        swarm_models=contract.get("swarm_models"),
        round_num=round_num,
        fp=str(contract["fp"]),
        card_key=str(contract["card_key"]),
        effective_mode=contract.get("mode") or args.mode or "cli",
        nonce=str(contract["nonce"]),
        rework=rework,
        auto_rework=False,
        parent_fp=str(parent_fp).strip() if (rework and parent_fp is not None) else None,
        root_fp=root_fp,
        rework_index=rework_index,
        max_rework_rounds=contract.get("max_rework_rounds"),
        rework_until=contract.get("rework_until"),
        review_report=review_report,
        rework_note=rework_note,
    )


def handle_grant_rework(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    target_fp = (args.fp or args.parent_fp or "").strip()
    if not target_fp:
        raise SystemExit("[ERROR] --grant-rework 需要 --fp <父轮次fp>（或 --parent-fp）。")
    if not args.reason or not args.reason.strip():
        raise SystemExit("[ERROR] --grant-rework 需要 --reason 记录用户授权依据。")
    max_rework_rounds = parse_max_rework_rounds(args.max_rework_rounds)
    rework_until = parse_rework_until(args.rework_until)
    if max_rework_rounds is None and rework_until is None:
        raise SystemExit("[ERROR] --grant-rework 至少需要提供 --max-rework-rounds 或 --rework-until 之一。")

    granted_at = utc_now_iso()

    def _grant_tx(ledger: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        records = ledger["records"]
        rec = records.get(target_fp)
        if not isinstance(rec, dict):
            raise DispatchBlockedError(
                "REWORK_PARENT_NOT_FOUND",
                f"[ERROR] 账本中未找到 fp={target_fp}。",
                fp=target_fp,
            )
        if rec.get("status") not in ("success", "superseded"):
            raise DispatchBlockedError(
                "REWORK_PARENT_INVALID_STATUS",
                f"[BLOCKED] 记录 fp={target_fp} 当前状态为 {rec.get('status')!r}，仅 success/superseded 可追加返修授权。",
                fp=target_fp,
                status=rec.get("status"),
            )

        target_ws_canon = _record_workspace_canonical(rec)
        target_card_key = str(rec.get("card_key") or "").strip()
        target_card_id = str(rec.get("card_id") or "").strip()
        target_card_path_canon = _record_card_path_canonical(rec)
        if not target_ws_canon or not target_card_key or not target_card_id:
            raise DispatchBlockedError(
                "REWORK_CHAIN_INVALID",
                f"[BLOCKED] 记录 fp={target_fp} 缺少有效 workspace / card_key / card_id，无法授权返修。",
                fp=target_fp,
            )
        if args.workspace:
            if norm_canonical_path(args.workspace) != target_ws_canon:
                raise DispatchBlockedError(
                    "REWORK_CHAIN_WORKSPACE_MISMATCH",
                    f"[BLOCKED] --workspace 与 fp={target_fp} 所属工作区不一致。",
                    fp=target_fp,
                )
        if args.card:
            if args.card.strip().lower() != target_card_id.lower():
                raise DispatchBlockedError(
                    "REWORK_CARD_MISMATCH",
                    f"[BLOCKED] --card={args.card!r} 与 fp={target_fp} 所属任务卡 {target_card_id!r} 不一致。",
                    fp=target_fp,
                )

        # Validate the ENTIRE authorization chain from target_fp all the way up to root_fp
        _chain, verified_root_fp, root_rec = validate_rework_chain(
            records,
            target_fp,
            expected_ws_canon=target_ws_canon,
            expected_card_key=target_card_key,
            expected_card_id=target_card_id,
            expected_card_path_canon=target_card_path_canon or None,
        )

        grant_entry = {
            "granted_at": granted_at,
            "target_fp": target_fp,
            "max_rework_rounds": max_rework_rounds,
            "rework_until": rework_until,
            "reason": args.reason.strip(),
        }
        # Always persist authoritative budget on the verified root record (and mirror onto target_rec if distinct)
        if max_rework_rounds is not None:
            root_rec["max_rework_rounds"] = max_rework_rounds
        if rework_until is not None:
            root_rec["rework_until"] = rework_until
        root_grants = list(root_rec.get("rework_grants") or [])
        root_grants.append(grant_entry)
        root_rec["rework_grants"] = root_grants

        if target_fp != verified_root_fp:
            rec["max_rework_rounds"] = root_rec.get("max_rework_rounds")
            rec["rework_until"] = root_rec.get("rework_until")
            target_grants = list(rec.get("rework_grants") or [])
            target_grants.append(grant_entry)
            rec["rework_grants"] = target_grants

        return True, {
            "fp": target_fp,
            "root_fp": verified_root_fp,
            "card_id": root_rec.get("card_id"),
            "max_rework_rounds": root_rec.get("max_rework_rounds"),
            "rework_until": root_rec.get("rework_until"),
            "granted_at": granted_at,
            "reason": args.reason.strip(),
        }

    try:
        res = update_ledger_atomic(paths["ledger"], _grant_tx)
    except DispatchBlockedError as exc:
        return _emit_blocked(exc.action, exc.message, **exc.extra)
    print(json.dumps({"ok": True, "action": "REWORK_AUTHORIZED", **res}, ensure_ascii=False, indent=2))
    return 0


def handle_auto_rework(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    """Auto-open a clean new rework window ONLY when user explicitly granted a round cap
    (`--max-rework-rounds`) or deadline (`--rework-until`) on the verified same-card/same-workspace root."""
    if args.max_rework_rounds is not None or args.rework_until is not None:
        return _emit_blocked(
            "REWORK_SELF_AUTH_FORBIDDEN",
            "[BLOCKED] G1-REWORK --auto-rework 不可现场自授 --max-rework-rounds 或 --rework-until，"
            "须由首派确认或 --grant-rework 预先授权。",
        )
    if not args.workspace or not args.card:
        return _emit_blocked(
            "REWORK_INVALID_ARGS",
            "[ERROR] --auto-rework 需要 --workspace 与 --card 参数。",
        )
    parent_fp = (args.parent_fp or args.fp or "").strip()
    if not parent_fp:
        return _emit_blocked(
            "REWORK_MISSING_PARENT",
            "[ERROR] --auto-rework 需要 --parent-fp <上一轮已授权fp>。",
        )
    review_report = args.review_report.strip() if args.review_report and args.review_report.strip() else None
    rework_note = args.rework_note.strip() if args.rework_note and args.rework_note.strip() else None
    if not review_report and not rework_note:
        return _emit_blocked(
            "REWORK_MISSING_EVIDENCE",
            "[BLOCKED] G1-REWORK --auto-rework 必须提供 --review-report 或 --rework-note 说明复核依据。",
        )

    ws = display_path(args.workspace, expand_unc=args.expand_unc)
    if not ws.is_dir():
        return _emit_blocked("REWORK_WORKSPACE_MISSING", f"[ERROR] 工作区目录不存在：{ws}")
    try:
        card_path = find_card(ws, args.card)
        _status, _exec_prompt, exec_prompt_sha = validate_card_dispatchable(card_path, allow_rework=True)
    except SystemExit as exc:
        return _emit_blocked("REWORK_STATUS_BLOCKED", str(exc))

    ws_canon = norm_canonical_path(ws)
    card_path_canon = norm_canonical_path(card_path)
    resolved_card = canonical_path(card_path)
    expected_card_key = hashlib.sha256(resolved_card.encode("utf-8")).hexdigest()[:16]

    ledger = load_ledger(paths["ledger"])
    records = ledger["records"]

    # Validate the ENTIRE authorization chain from parent_fp up to verified root_fp
    try:
        chain, root_fp, root_rec = validate_rework_chain(
            records,
            parent_fp,
            expected_ws_canon=ws_canon,
            expected_card_key=expected_card_key,
            expected_card_id=args.card,
            expected_card_path_canon=card_path_canon,
        )
        parent_rec = chain[0][1]
        max_rework_rounds, rework_until = _resolve_root_rework_budget(root_rec)
    except DispatchBlockedError as exc:
        return _emit_blocked(exc.action, exc.message, **exc.extra)

    # HARD GATE 1: Must have explicit round cap OR deadline authorized on the verified root record
    if max_rework_rounds is None and rework_until is None:
        return _emit_blocked(
            "REWORK_UNAUTHORIZED",
            "[BLOCKED] G1-REWORK 未授予返修轮次上限（--max-rework-rounds）或规定截止时间（--rework-until），"
            "禁止免确认自动开新返修窗；请先运行 --dry-run --rework 等待用户确认。",
            parent_fp=parent_fp,
            root_fp=root_fp,
        )

    # HARD GATE 2: Deadline check (strictly from verified root record)
    if rework_until is not None:
        until_dt = parse_iso(str(rework_until))
        if until_dt is None or utc_now() >= until_dt:
            return _emit_blocked(
                "REWORK_DEADLINE_EXCEEDED",
                f"[BLOCKED] G1-REWORK 已超过用户规定的返修截止时间（rework_until={rework_until}），"
                "禁止自动开新窗；请先运行 --dry-run --rework 等待用户确认。",
                parent_fp=parent_fp,
                root_fp=root_fp,
                rework_until=rework_until,
            )

    # Compute next round & rework_index strictly scoped to the verified root + same workspace + same card
    max_existing_round, root_round, rework_count_under_root = _count_root_rework_usage(
        records,
        expected_ws_canon=ws_canon,
        expected_card_key=expected_card_key,
        expected_card_id=args.card,
        expected_card_path_canon=card_path_canon,
        verified_root_fp=root_fp,
        root_rec=root_rec,
        parent_rec=parent_rec,
    )

    if args.round_explicit:
        next_round = int(args.round)
        if next_round <= max_existing_round:
            return _emit_blocked(
                "REWORK_INVALID_ROUND",
                f"[BLOCKED] G1-REWORK --round={next_round} 必须大于当前卡已执行最大轮次 {max_existing_round}。",
                requested_round=next_round,
                max_existing_round=max_existing_round,
            )
    else:
        next_round = max_existing_round + 1

    rework_index = max(next_round - root_round, rework_count_under_root + 1)

    # HARD GATE 3: Round cap check (strictly scoped to verified root record)
    if max_rework_rounds is not None:
        cap = int(max_rework_rounds)
        if rework_index > cap:
            return _emit_blocked(
                "REWORK_ROUND_LIMIT_EXCEEDED",
                f"[BLOCKED] G1-REWORK 已超出用户授权返修轮次上限（当前第 {rework_index} 次返修 > 上限 {cap} 次），"
                "禁止自动开新窗；请先运行 --dry-run --rework 等待用户确认。",
                rework_index=rework_index,
                max_rework_rounds=cap,
                root_fp=root_fp,
            )

    if review_report and not rework_note:
        extracted = extract_review_report_issues(review_report, ws)
        if extracted:
            rework_note = extracted

    # Inherit execution identity from parent unless explicitly overridden
    agent = args.agent or str(parent_rec.get("agent") or "")
    model = args.model if args.model is not None else parent_rec.get("model")
    effort = args.effort if args.effort is not None else parent_rec.get("effort")
    route = args.route if args.route is not None else parent_rec.get("route")
    assistant = args.assistant if args.assistant is not None else parent_rec.get("assistant")
    worktree = bool(args.worktree) if args.worktree else bool(parent_rec.get("worktree"))
    branch = args.branch if args.branch is not None else parent_rec.get("branch")
    swarm = bool(args.swarm) if args.swarm else bool(parent_rec.get("swarm"))
    swarm_models = (
        parse_swarm_models(args.swarm_models)
        if args.swarm_models is not None
        else parent_rec.get("swarm_models")
    )
    if swarm and agent != "antigravity":
        return _emit_blocked(
            "REWORK_INVALID_SWARM_AGENT",
            f"[BLOCKED] --swarm 仅支持 antigravity 智能体，当前解析为 {agent}。",
            agent=agent,
        )
    effective_mode = args.mode or str(parent_rec.get("mode") or "cli")

    card_key, fp = compute_keys(
        card_path,
        exec_prompt_sha,
        agent,
        model,
        effort,
        assistant,
        next_round,
        route=route,
        worktree=worktree,
        branch=branch,
        swarm=swarm,
        swarm_models=swarm_models,
    )

    return _execute_dispatch_locked(
        args,
        paths,
        ws=ws,
        card_path=card_path,
        card_id=args.card,
        exec_prompt_sha=exec_prompt_sha,
        agent=agent,
        model=model,
        effort=effort,
        route=route,
        assistant=assistant,
        worktree=worktree,
        branch=branch,
        swarm=swarm,
        swarm_models=swarm_models,
        round_num=next_round,
        fp=fp,
        card_key=card_key,
        effective_mode=effective_mode,
        nonce=None,
        rework=True,
        auto_rework=True,
        parent_fp=parent_fp,
        root_fp=root_fp,
        rework_index=rework_index,
        max_rework_rounds=max_rework_rounds,
        rework_until=rework_until,
        review_report=review_report,
        rework_note=rework_note,
    )


def handle_commit(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    if not args.fp or not args.session_key:
        raise SystemExit("[ERROR] --commit 需要 --fp 与 --session-key 参数。")
    clean_skey = args.session_key.strip()

    def _commit_tx(ledger: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        rec = ledger["records"].get(args.fp)
        if not isinstance(rec, dict):
            raise SystemExit(f"[ERROR] 账本中未找到 fp={args.fp}。")
        if rec.get("status") != "pending":
            raise SystemExit(
                f"[BLOCKED] 记录 fp={args.fp} 当前状态为 {rec.get('status')!r}，仅 pending 可 --commit。"
            )
        rec["status"] = "success"
        rec["sessionKey"] = clean_skey
        rec["committed_at"] = utc_now_iso()
        return True, dict(rec)

    rec = update_ledger_atomic(paths["ledger"], _commit_tx)

    remove_lock_if_matches(paths["locks"] / f"dispatch_{args.fp}.lock", expected_fp=args.fp)
    if rec.get("card_key"):
        remove_lock_if_matches(paths["locks"] / f"card_{rec['card_key']}.lock", expected_fp=args.fp)

    print(json.dumps({
        "ok": True,
        "action": "COMMITTED",
        "fp": args.fp,
        "sessionKey": rec["sessionKey"],
    }, ensure_ascii=False, indent=2))
    return 0


def handle_fail(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    if not args.fp:
        raise SystemExit("[ERROR] --fail 需要 --fp 参数。")
    err_msg = args.error or "marked failed by caller"

    def _fail_tx(ledger: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        rec = ledger["records"].get(args.fp)
        if not isinstance(rec, dict):
            raise SystemExit(f"[ERROR] 账本中未找到 fp={args.fp}。")
        if rec.get("status") != "pending":
            raise SystemExit(
                f"[BLOCKED] 记录 fp={args.fp} 当前状态为 {rec.get('status')!r}，仅 pending 可 --fail。"
            )
        rec["status"] = "failure"
        rec["error_code"] = "mcp_or_caller_failure"
        rec["error_msg"] = err_msg
        rec["failed_at"] = utc_now_iso()
        return True, dict(rec)

    rec = update_ledger_atomic(paths["ledger"], _fail_tx)

    remove_lock_if_matches(paths["locks"] / f"dispatch_{args.fp}.lock", expected_fp=args.fp)
    if rec.get("card_key"):
        remove_lock_if_matches(paths["locks"] / f"card_{rec['card_key']}.lock", expected_fp=args.fp)

    print(json.dumps({
        "ok": True,
        "action": "MARKED_FAILURE",
        "fp": args.fp,
        "error_msg": rec["error_msg"],
    }, ensure_ascii=False, indent=2))
    return 0


def handle_status(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    ledger = load_ledger(paths["ledger"])
    records = ledger["records"]
    filtered: dict[str, Any] = {}
    for fp, rec in records.items():
        if not isinstance(rec, dict):
            continue
        if args.fp and fp != args.fp:
            continue
        if args.card and str(rec.get("card_id", "")).lower() != args.card.lower():
            continue
        filtered[fp] = rec

    locks: list[dict[str, Any]] = []
    if paths["locks"].is_dir():
        for lf in sorted(paths["locks"].glob("*.lock")):
            try:
                meta = json.loads(lf.read_text(encoding="utf-8"))
            except Exception:
                meta = {"raw": lf.read_text(encoding="utf-8", errors="replace")}
            locks.append({
                "file": lf.name,
                "path": str(lf),
                "pid_alive": is_pid_alive(meta.get("pid")) if isinstance(meta, dict) else False,
                "detached_hold": bool(meta.get("detached_hold")) if isinstance(meta, dict) else False,
                "meta": meta,
            })

    print(json.dumps({
        "ok": True,
        "action": "STATUS",
        "ledger_path": str(paths["ledger"]),
        "count": len(filtered),
        "records": filtered,
        "active_locks": locks,
    }, ensure_ascii=False, indent=2))
    return 0


def _match_live_session(rec: dict[str, Any], sessions: list[Any]) -> tuple[str | None, list[str]]:
    """Return `(matched_session_key, ambiguous_session_keys)`.

    Always verifies live session `workdir` against target workspace using canonical
    normalized paths (`norm_canonical_path`), and enforces strict priority:
      - P1: exact raw string equality on structured `clientRef == expected_ref` (NO `.strip()`!)
      - P2: exact `[dispatch_ref:<ref>]` or token-bounded match in `preview`/`title`, ONLY for
            sessions whose structured `clientRef` is absent/empty (any non-empty mismatched
            `clientRef` is rejected without preview fallback)
      - P3: legacy heuristic fallback ONLY when record has no `client_ref`
    Multiple distinct live matches at the same priority level return `(None, unique_keys)`
    so `--reconcile` reports `ambiguous_live_sessions` and keeps pending/locks intact.
    """
    client_ref = str(rec.get("client_ref") or "")
    card_id = str(rec.get("card_id") or "")
    rec_agent = str(rec.get("agent") or "").strip().lower()
    rec_ws_raw = str(rec.get("workspace_canonical") or rec.get("workspace") or "").strip()
    ws_norm = norm_canonical_path(rec_ws_raw) if rec_ws_raw else ""
    started_dt = parse_iso(rec.get("started_at"))

    def _workdir_and_agent_ok(sess: dict[str, Any]) -> bool:
        if ws_norm:
            s_ws_raw = str(sess.get("workdir") or "").strip()
            if not s_ws_raw:
                return False
            if norm_canonical_path(s_ws_raw) != ws_norm:
                return False
        s_agent = str(sess.get("agent") or "").strip().lower()
        if rec_agent and s_agent and s_agent != rec_agent:
            return False
        return True

    def _finalize(matches: list[str]) -> tuple[str | None, list[str]]:
        unique: list[str] = []
        for k in matches:
            if k not in unique:
                unique.append(k)
        if len(unique) == 1:
            return unique[0], []
        if len(unique) > 1:
            return None, unique
        return None, []

    if client_ref:
        # Priority 1: strict RAW equality on structured `clientRef` (NO `.strip()`!)
        p1_matches: list[str] = []
        for sess in sessions:
            if not isinstance(sess, dict):
                continue
            skey = sess.get("sessionKey")
            if not isinstance(skey, str) or not skey.strip():
                continue
            if not _workdir_and_agent_ok(sess):
                continue
            sess_cref = sess.get("clientRef")
            if isinstance(sess_cref, str) and sess_cref == client_ref:
                p1_matches.append(skey.strip())
        if p1_matches:
            return _finalize(p1_matches)

        # Priority 2: exact `[dispatch_ref:<ref>]` or token-bounded match in preview/title.
        # Reject any session carrying a non-empty structured `clientRef` without preview fallback.
        exact_tag = f"[dispatch_ref:{client_ref}]"
        bounded_re = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(client_ref)}(?![A-Za-z0-9_-])")
        p2_matches: list[str] = []
        for sess in sessions:
            if not isinstance(sess, dict):
                continue
            skey = sess.get("sessionKey")
            if not isinstance(skey, str) or not skey.strip():
                continue
            if not _workdir_and_agent_ok(sess):
                continue
            sess_cref = sess.get("clientRef")
            if isinstance(sess_cref, str) and sess_cref != "":
                continue
            for field in ("preview", "title"):
                val = sess.get(field)
                if not isinstance(val, str) or not val:
                    continue
                if exact_tag in val or bounded_re.search(val):
                    p2_matches.append(skey.strip())
                    break
        return _finalize(p2_matches)

    # Priority 3: fallback heuristic ONLY when legacy pending record has no client_ref
    p3_matches: list[str] = []
    for sess in sessions:
        if not isinstance(sess, dict):
            continue
        skey = sess.get("sessionKey")
        if not isinstance(skey, str) or not skey.strip():
            continue
        if not _workdir_and_agent_ok(sess):
            continue
        created_ms = sess.get("createdAt")
        if isinstance(created_ms, (int, float)) and started_dt is not None:
            s_dt = datetime.fromtimestamp(created_ms / 1000.0, tz=timezone.utc)
            delta = (s_dt - started_dt).total_seconds()
            text_blob = " ".join(str(sess.get(k) or "") for k in ("preview", "title"))
            if -15.0 <= delta <= 300.0 and card_id and card_id.lower() in text_blob.lower():
                p3_matches.append(skey.strip())
    return _finalize(p3_matches)


def handle_reconcile(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    ledger_snap = load_ledger(paths["ledger"])
    records_snap = ledger_snap["records"]
    now = utc_now()
    lock_ttl = max(0, int(args.lock_ttl))

    results: list[dict[str, Any]] = []
    orphan_reclaimed: list[dict[str, Any]] = []
    orphan_skipped_active: list[dict[str, Any]] = []

    # Part 1: Reconcile pending ledger records
    mirasim_cmd: list[str] | None = None
    for fp, rec in list(records_snap.items()):
        if not isinstance(rec, dict) or rec.get("status") != "pending":
            continue
        if args.fp and fp != args.fp:
            continue

        fp_lock = paths["locks"] / f"dispatch_{fp}.lock"
        card_lock = paths["locks"] / f"card_{rec.get('card_key')}.lock" if rec.get("card_key") else None

        lock_pid = rec.get("pid")
        rec_started = parse_iso(rec.get("started_at"))
        fp_lmeta: dict[str, Any] = {}
        card_lmeta: dict[str, Any] = {}
        if fp_lock.is_file():
            try:
                raw_m = json.loads(fp_lock.read_text(encoding="utf-8"))
                if isinstance(raw_m, dict):
                    fp_lmeta = raw_m
                    lock_pid = fp_lmeta.get("pid", lock_pid)
            except Exception:
                pass
        if card_lock and card_lock.is_file():
            try:
                raw_c = json.loads(card_lock.read_text(encoding="utf-8"))
                if isinstance(raw_c, dict):
                    card_lmeta = raw_c
            except Exception:
                pass

        # Use earliest valid started_at between ledger and lock (ensures backdated timeout tests work)
        started_candidates = [
            dt
            for dt in (
                rec_started,
                parse_iso(fp_lmeta.get("started_at")),
                parse_iso(card_lmeta.get("started_at")),
            )
            if dt is not None
        ]
        started_dt = min(started_candidates) if started_candidates else None

        is_detached_hold = (
            bool(rec.get("detached_hold"))
            or rec.get("mode") == "mcp-lock"
            or bool(fp_lmeta.get("detached_hold"))
            or bool(card_lmeta.get("detached_hold"))
        )

        if is_detached_hold:
            ttl_candidates = [
                int(v)
                for v in (
                    rec.get("hold_ttl_sec"),
                    fp_lmeta.get("hold_ttl_sec"),
                    card_lmeta.get("hold_ttl_sec"),
                )
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
            ]
            eff_hold_ttl = min(ttl_candidates) if ttl_candidates else DEFAULT_HOLD_TTL_SEC
            exp_candidates = [
                dt
                for dt in (
                    parse_iso(rec.get("hold_expires_at")),
                    parse_iso(fp_lmeta.get("hold_expires_at")),
                    parse_iso(card_lmeta.get("hold_expires_at")),
                )
                if dt is not None
            ]
            hold_exp_dt = min(exp_candidates) if exp_candidates else None
            age_sec = (now - started_dt).total_seconds() if started_dt else float(eff_hold_ttl + 1)
            hold_expired = (age_sec > eff_hold_ttl) or (hold_exp_dt is not None and now > hold_exp_dt)
            if not hold_expired and not args.force_reconcile:
                results.append({
                    "fp": fp,
                    "outcome": "detached_hold_active_skipped",
                    "detached_hold": True,
                    "hold_ttl_sec": eff_hold_ttl,
                    "age_seconds": round(age_sec, 1),
                })
                continue
        else:
            alive = is_pid_alive(lock_pid)
            age_sec = (now - started_dt).total_seconds() if started_dt else float(lock_ttl + 1)
            expired = age_sec > lock_ttl
            if alive and not expired and not args.force_reconcile:
                results.append({
                    "fp": fp,
                    "outcome": "still_active_skipped",
                    "pid": lock_pid,
                    "age_seconds": round(age_sec, 1),
                })
                continue

        if mirasim_cmd is None:
            try:
                mirasim_cmd = resolve_mirasim_cmd(args.mirasim_cmd)
            except SystemExit as exc:
                results.append({
                    "fp": fp,
                    "outcome": "host_unreachable_kept_pending",
                    "reason": str(exc),
                })
                continue

        rc, sess_data, out, err = run_mirasim_json(
            mirasim_cmd,
            args.port,
            ["sessions", "--cwd", str(rec.get("workspace") or ""), "--full"],
        )
        if rc != 0 or not isinstance(sess_data, list):
            results.append({
                "fp": fp,
                "outcome": "host_unreachable_kept_pending",
                "returncode": rc,
                "reason": err or out or "invalid sessions JSON",
            })
            continue

        matched_key, ambiguous_keys = _match_live_session(rec, sess_data)
        reconciled_at = utc_now_iso()
        if ambiguous_keys:
            results.append({
                "fp": fp,
                "outcome": "ambiguous_live_sessions",
                "matched_session_keys": ambiguous_keys,
                "reason": (
                    f"匹配到多个实时会话（{len(ambiguous_keys)} 个），保守维持 pending 与双锁，"
                    "请人工核查后执行 --commit 或 --void。"
                ),
            })
            continue
        if matched_key:
            def _apply_reconcile_ok(ledger: dict[str, Any]) -> tuple[bool, bool]:
                cur = ledger["records"].get(fp)
                if not isinstance(cur, dict) or cur.get("status") != "pending":
                    return False, False
                cur["status"] = "success"
                cur["sessionKey"] = matched_key
                cur["reconciled_at"] = reconciled_at
                cur["reconcile_outcome"] = "matched_live_session"
                return True, True

            applied = update_ledger_atomic(paths["ledger"], _apply_reconcile_ok)
            if applied:
                remove_lock_if_matches(fp_lock, expected_fp=fp)
                if card_lock:
                    remove_lock_if_matches(card_lock, expected_fp=fp)
                results.append({
                    "fp": fp,
                    "outcome": "reconciled_success",
                    "sessionKey": matched_key,
                })
        else:
            def _apply_reconcile_fail(ledger: dict[str, Any]) -> tuple[bool, bool]:
                cur = ledger["records"].get(fp)
                if not isinstance(cur, dict) or cur.get("status") != "pending":
                    return False, False
                cur["status"] = "failure"
                cur["error_code"] = "reconciled_no_session"
                cur["error_msg"] = "reconciled against live sessions: no matching session created"
                cur["reconciled_at"] = reconciled_at
                cur["reconcile_outcome"] = "no_live_session"
                return True, True

            applied = update_ledger_atomic(paths["ledger"], _apply_reconcile_fail)
            if applied:
                remove_lock_if_matches(fp_lock, expected_fp=fp)
                if card_lock:
                    remove_lock_if_matches(card_lock, expected_fp=fp)
                results.append({
                    "fp": fp,
                    "outcome": "reconciled_failure",
                    "error_code": "reconciled_no_session",
                })

    # Part 2: Orphan-lock recovery (re-read latest ledger so Part 1 & concurrent writes are reflected)
    latest_records = load_ledger(paths["ledger"])["records"]
    if paths["locks"].is_dir():
        for lf in sorted(paths["locks"].glob("*.lock")):
            if not (lf.name.startswith("card_") or lf.name.startswith("dispatch_")):
                continue
            try:
                meta = json.loads(lf.read_text(encoding="utf-8"))
                if not isinstance(meta, dict):
                    meta = {}
            except Exception:
                meta = {}

            l_fp = meta.get("fp")
            if args.fp and l_fp and l_fp != args.fp:
                continue

            rec = latest_records.get(l_fp) if l_fp else None
            # If the lock belongs to an active pending ledger record (already handled in Part 1), skip
            if isinstance(rec, dict) and rec.get("status") == "pending":
                continue

            # Otherwise this lock is an orphan (crashed before ledger write OR left behind after terminal state)
            l_pid = meta.get("pid")
            l_started = parse_iso(meta.get("started_at"))
            if l_started is None:
                l_started = datetime.fromtimestamp(lf.stat().st_mtime, tz=timezone.utc)
            age_sec = (now - l_started).total_seconds()
            alive = is_pid_alive(l_pid)
            is_terminal_rec = isinstance(rec, dict) and rec.get("status") in ("success", "failure", "voided", "superseded")

            if is_terminal_rec or (not alive) or (age_sec > lock_ttl) or args.force_reconcile:
                try:
                    lf.unlink()
                    orphan_reclaimed.append({
                        "file": lf.name,
                        "fp": l_fp,
                        "pid": l_pid,
                        "pid_alive": alive,
                        "age_seconds": round(age_sec, 1),
                        "reason": (
                            f"terminal_ledger({rec.get('status')})"
                            if is_terminal_rec
                            else ("dead_pid_orphan" if not alive else "lease_expired_orphan")
                        ),
                    })
                except OSError:
                    pass
            else:
                orphan_skipped_active.append({
                    "file": lf.name,
                    "fp": l_fp,
                    "pid": l_pid,
                    "age_seconds": round(age_sec, 1),
                })

    print(json.dumps({
        "ok": True,
        "action": "RECONCILED",
        "pending_results": results,
        "reclaimed_orphan_locks": orphan_reclaimed,
        "active_locks_kept": orphan_skipped_active,
    }, ensure_ascii=False, indent=2))
    return 0


def handle_void(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    fp = args.void
    reason = (args.reason or "").strip()
    if not reason:
        raise SystemExit("[ERROR] --void 必须提供非空 --reason 说明作废原因。")

    def _void_tx(ledger: dict[str, Any]) -> tuple[bool, tuple[bool, dict[str, Any]]]:
        rec = ledger["records"].get(fp)
        if not isinstance(rec, dict):
            raise SystemExit(f"[ERROR] 账本中未找到 fp={fp}。")
        if rec.get("status") == "voided":
            return False, (True, dict(rec))

        history = list(rec.get("history", []))
        prev_snap = {k: v for k, v in rec.items() if k != "history"}
        history.append(prev_snap)

        rec["history"] = history
        rec["status"] = "voided"
        rec["voided_at"] = utc_now_iso()
        rec["void_reason"] = reason
        return True, (False, dict(rec))

    already_voided, rec = update_ledger_atomic(paths["ledger"], _void_tx)
    if already_voided:
        print(json.dumps({
            "ok": True,
            "action": "ALREADY_VOIDED",
            "fp": fp,
            "record": rec,
        }, ensure_ascii=False, indent=2))
        return 0

    removed_locks: list[str] = []
    fp_lock = paths["locks"] / f"dispatch_{fp}.lock"
    if remove_lock_if_matches(fp_lock, expected_fp=fp):
        removed_locks.append(fp_lock.name)
    if rec.get("card_key"):
        card_lock = paths["locks"] / f"card_{rec['card_key']}.lock"
        if remove_lock_if_matches(card_lock, expected_fp=fp):
            removed_locks.append(card_lock.name)

    print(json.dumps({
        "ok": True,
        "action": "VOIDED",
        "fp": fp,
        "void_reason": reason,
        "removed_locks": removed_locks,
    }, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Atomic, idempotent two-phase Mirasim new-window executor dispatcher."
    )
    ap.add_argument("--workspace", default=None, help="Target workspace root directory.")
    ap.add_argument("--card", default=None, help="Task card ID, e.g. T27.")
    ap.add_argument("--agent", default=None, help="Target Mirasim agent id (e.g. antigravity, claude, codex, pi).")
    ap.add_argument("--model", default=None, help="Target model id from agent catalog.")
    ap.add_argument("--effort", default=None, help="Reasoning effort rung (e.g. low, medium, high, max).")
    ap.add_argument("--route", choices=("own", "platform"), default=None, help="Optional account route override.")
    ap.add_argument("--assistant", default=None, help="Optional Mirasim assistant id.")
    ap.add_argument("--worktree", action="store_true", help="Open a linked Git worktree (blocked on non-Git dirs).")
    ap.add_argument("--allow-dirty-worktree", action="store_true", help="Allow --worktree on a dirty Git repo.")
    ap.add_argument("--branch", default=None, help="Optional Git branch name (blocked on non-Git dirs).")
    ap.add_argument("--swarm", action="store_true",
                    help="Activate native /swarm mode in the new window (antigravity only; prepends '/swarm ' and lets the coordinator choose suitable subagents).")
    ap.add_argument("--swarm-models", default=None,
                    help="Optional comma-separated model allowlist for --swarm (omit to let coordinator choose suitable models from the host pool).")
    ap.add_argument("--round", type=int, default=None, help="Execution round number for idempotency key (default: 1).")
    ap.add_argument("--rework", action="store_true",
                    help="Mark dispatch as clean new-window rework (allows 🔵待收口/🟡待复核/⛔退回/⬜可派; round >= 2).")
    ap.add_argument("--parent-fp", default=None,
                    help="Parent dispatch fingerprint for --auto-rework / --rework / --grant-rework.")
    ap.add_argument("--max-rework-rounds", type=int, default=None,
                    help="Explicit user-authorized maximum clean rework rounds (>= 1); omit to require manual confirmation.")
    ap.add_argument("--rework-until", default=None,
                    help="Explicit user-authorized rework deadline in ISO-8601 (e.g. 2026-12-27T09:00:00+08:00).")
    ap.add_argument("--review-report", default=None,
                    help="Path to independent review report justifying this rework round (auto-extracts ## 会出错 when --rework-note is omitted).")
    ap.add_argument("--rework-note", default=None,
                    help="Concise rework summary injected into the fresh rework window.")
    ap.add_argument("--expand-unc", action="store_true",
                    help="Expand Windows mapped drives / symlinks to UNC/resolved paths for external workdir and prompt text (default: preserve mapped drive letters).")
    ap.add_argument("--quiet", choices=("default", "true", "false"), default="default",
                    help="Optional --quiet override for new session.")
    ap.add_argument("--timeout", type=int, default=15000, help="Handshake timeout in ms for CLI prompt (default: 15000).")
    ap.add_argument("--ttl", type=int, default=1800, help="Confirmation nonce TTL in seconds (default: 1800 = 30 min).")
    ap.add_argument("--lock-ttl", type=int, default=120, help="Orphan/pending lock lease TTL in seconds for --reconcile.")
    ap.add_argument("--hold-ttl", type=int, default=DEFAULT_HOLD_TTL_SEC,
                    help="Detached hold grace TTL in seconds for --mode mcp-lock before --reconcile may reclaim (default: 600).")
    ap.add_argument("--port", type=int, default=4970, help="Mirasim local server port (default: 4970).")

    # Action modes
    ap.add_argument("--dry-run", action="store_true",
                    help="Phase 1 (default safe mode): validate gates and persist 128-bit confirmation nonce.")
    ap.add_argument("--confirm-nonce", default=None,
                    help="Phase 2: consume one-time nonce, acquire O_EXCL locks, and dispatch.")
    ap.add_argument("--auto-rework", action="store_true",
                    help="Authorized clean new-window rework (ONLY when parent chain holds valid --max-rework-rounds or --rework-until).")
    ap.add_argument("--grant-rework", action="store_true",
                    help="Attach user-authorized --max-rework-rounds / --rework-until to an existing dispatched fp (requires --reason).")
    ap.add_argument("--mode", choices=("cli", "mcp-lock"), default=None,
                    help="Execution backend: cli (default at dispatch) or mcp-lock (return locked MCP contract).")
    ap.add_argument("--commit", action="store_true", help="Finalize mcp-lock pending record to success.")
    ap.add_argument("--fail", action="store_true", help="Finalize mcp-lock pending record to failure.")
    ap.add_argument("--fp", default=None, help="Dispatch fingerprint (used by --commit/--fail/--status/--reconcile/--grant-rework).")
    ap.add_argument("--session-key", default=None, help="SessionKey returned by MCP prompt (for --commit).")
    ap.add_argument("--error", default=None, help="Failure reason (for --fail).")
    ap.add_argument("--status", action="store_true", help="Show ledger records and active lock files.")
    ap.add_argument("--reconcile", action="store_true", help="Reconcile pending records and reclaim orphan locks.")
    ap.add_argument("--force-reconcile", action="store_true", help="Force reconcile even if PID appears alive.")
    ap.add_argument("--void", default=None, metavar="FP", help="Manually void a ledger record (requires --reason).")
    ap.add_argument("--reason", default=None, help="Reason for --void or --grant-rework.")

    # Isolation / test injection overrides
    ap.add_argument("--state-dir", default=None, help="Base state directory (default: ~/.mirasim).")
    ap.add_argument("--state-path", default=None, help="Explicit ledger file path.")
    ap.add_argument("--mirasim-cmd", default=None, help="Override Mirasim CLI executable (for custom install or tests).")

    args = ap.parse_args(argv)
    args.round_explicit = args.round is not None
    if args.round is None:
        args.round = 1

    paths = get_paths(args.state_dir, args.state_path)

    actions = [
        bool(args.dry_run),
        bool(args.confirm_nonce),
        bool(args.auto_rework),
        bool(args.grant_rework),
        bool(args.commit),
        bool(args.fail),
        bool(args.status),
        bool(args.reconcile),
        bool(args.void),
    ]
    if sum(actions) > 1:
        raise SystemExit(
            "[ERROR] 操作模式互斥：--dry-run / --confirm-nonce / --auto-rework / --grant-rework / "
            "--commit / --fail / --status / --reconcile / --void 不可混用。"
        )

    if args.status:
        return handle_status(args, paths)
    if args.reconcile:
        return handle_reconcile(args, paths)
    if args.void:
        return handle_void(args, paths)
    if args.grant_rework:
        return handle_grant_rework(args, paths)
    if args.commit:
        return handle_commit(args, paths)
    if args.fail:
        return handle_fail(args, paths)
    if args.auto_rework:
        return handle_auto_rework(args, paths)
    if args.confirm_nonce:
        return handle_confirm_dispatch(args, paths)

    # Default safe mode: always --dry-run (never open a window without --confirm-nonce or authorized --auto-rework)
    return handle_dry_run(args, paths)


if __name__ == "__main__":
    raise SystemExit(main())
