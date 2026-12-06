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
    dispatch contract (`--mode mcp-lock`, recording `detached_hold=True` + `hold_ttl_sec`)
    finalized via `--commit` / `--fail`.
  - Never auto-approves interactive permission prompts or questions.

Recovery & Governance:
  - `--status`: inspects `pending` / `success` / `failure` / `voided` records and active locks.
  - `--reconcile`: reconciles dead/expired `pending` records against live `ui-cli sessions`
    (respecting `detached_hold=True` within `hold_ttl_sec` grace window; backfill `success`
    if session exists, mark `failure` if confirmed absent, keep `pending` if host
    unreachable) AND reclaims orphan lock files (`orphan-lock` recovery).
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
DISALLOW_STATUS_MARKERS = ("⏳", "🟡", "🔵", "✅", "⛔", "🗄️", "🟠", "执行中", "待复核", "待收口", "已收口", "退回", "作废", "待裁定")
DEFAULT_HOLD_TTL_SEC = 600
LEDGER_LOCK_TIMEOUT_SEC = 15.0
LEDGER_LOCK_STALE_SEC = 30.0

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

    seen: set[Path] = set()
    for rel in search_dirs:
        d = workspace / rel
        if d.is_dir():
            for f in sorted(d.glob("*.md")):
                rf = f.resolve()
                if rf not in seen and pattern.match(f.stem):
                    seen.add(rf)
                    candidates.append(f)
    if not candidates:
        raise SystemExit(f"[ERROR] 未在 {workspace} 下找到卡号 {card_id} 对应的任务卡。")
    if len(candidates) > 1:
        names = ", ".join(str(p) for p in candidates)
        raise SystemExit(f"[ERROR] 卡号 {card_id} 匹配到多张任务卡：{names}")
    return candidates[0]


def validate_card_dispatchable(card_path: Path) -> tuple[str, str, str]:
    """Validate G2: top-level status must be ⬜可派 and execution prompt must exist."""
    text = card_path.read_text(encoding="utf-8", errors="replace")
    m_status = re.search(r"^-\s*状态[：:]\s*([^\r\n]+)", text, flags=re.MULTILINE)
    status = m_status.group(1).strip() if m_status else ""
    status_clean = status.strip().strip("`*")
    matches_dispatchable = bool(
        re.match(r"^⬜\s*可派(?:\s*(?:[（(][^）)]*[）)]|—.*|–.*|-.*))?$", status_clean)
    )
    has_other = any(tok in status_clean for tok in DISALLOW_STATUS_MARKERS)
    has_negation = any(neg in status_clean for neg in ("不是可派", "非可派", "不可派"))
    if not matches_dispatchable or has_other or has_negation:
        raise SystemExit(
            f"[BLOCKED] G2 卡面状态门控失败：当前状态为 {status!r}，仅允许「⬜可派」任务卡派发执行方。"
        )

    m_prompt = re.search(
        r"^##\s*📋\s*执行方[^\r\n]*提示词[^\r\n]*\r?\n(.*?)(?=^##\s|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    if not m_prompt:
        raise SystemExit(f"[BLOCKED] 任务卡 {card_path.name} 缺少「## 📋 执行方…提示词」段落。")
    block = m_prompt.group(1)
    fence = re.search(r"(`{3,4})[^\r\n]*\r?\n(.*?)\r?\n\1", block, flags=re.DOTALL)
    exec_prompt = fence.group(2).strip() if fence else block.strip()
    if not exec_prompt:
        raise SystemExit(f"[BLOCKED] 任务卡 {card_path.name} 执行方提示词为空。")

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
    resolved_card = str(card_path.resolve())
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
) -> str:
    ident_parts = [f"agent={agent}"]
    if model:
        ident_parts.append(f"model={model}")
    if effort:
        ident_parts.append(f"effort={effort}")
    ident = ", ".join(ident_parts)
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
            f"严格按卡面「## 📋 执行方派发提示词」与 🔒 硬约束完成任务并自检交回。\n"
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
    )


def handle_dry_run(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    if not args.workspace or not args.card:
        raise SystemExit("[ERROR] --dry-run 需要 --workspace 与 --card 参数。")
    ws = Path(args.workspace).resolve()
    if not ws.is_dir():
        raise SystemExit(f"[ERROR] 工作区目录不存在：{ws}")

    card_path = find_card(ws, args.card)
    status, _exec_prompt, exec_prompt_sha = validate_card_dispatchable(card_path)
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
        "card_path": str(card_path.resolve()),
        "exec_prompt_sha": exec_prompt_sha,
        "workspace": str(ws),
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
        if str(Path(args.workspace).resolve()) != contract["workspace"]:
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

    # Re-verify live card path & execution prompt SHA (catch card tampering after dry-run)
    ws = Path(contract["workspace"]).resolve()
    card_path = find_card(ws, contract["card_id"])
    if str(card_path.resolve()) != contract["card_path"]:
        raise SystemExit("[BLOCKED] G1 任务卡路径已变更，请重新 --dry-run。")
    _status, _prompt, live_prompt_sha = validate_card_dispatchable(card_path)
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


def handle_confirm_dispatch(args: argparse.Namespace, paths: dict[str, Path]) -> int:
    # [G1] Consume nonce atomically
    contract = consume_nonce_atomically(paths, args.confirm_nonce, args)

    ws = Path(contract["workspace"]).resolve()
    card_path = Path(contract["card_path"]).resolve()
    card_id = str(contract["card_id"])
    agent = str(contract["agent"])
    model = contract.get("model")
    effort = contract.get("effort")
    route = contract.get("route")
    assistant = contract.get("assistant")
    worktree = bool(contract.get("worktree"))
    branch = contract.get("branch")
    swarm = bool(contract.get("swarm"))
    swarm_models = contract.get("swarm_models")
    round_num = int(contract.get("round", 1))
    fp = str(contract["fp"])
    card_key = str(contract["card_key"])

    # [G2] Re-check card status
    validate_card_dispatchable(card_path)
    # [G3] Re-check host capability & route
    mirasim_cmd = resolve_mirasim_cmd(args.mirasim_cmd)
    check_capability_and_route(mirasim_cmd, args.port, agent, model, route, assistant)
    # [G4] Re-check Git worktree gate
    check_git_worktree_gate(ws, worktree, branch, args.allow_dirty_worktree)

    # [G5] Dual O_EXCL locks in strict order: card lock FIRST, dispatch fp lock SECOND
    effective_mode = contract.get("mode") or args.mode or "cli"
    is_mcp_lock = effective_mode == "mcp-lock"
    hold_ttl_sec = max(0, int(args.hold_ttl))
    pid = os.getpid()
    client_ref = f"dispatch-{card_id}-{fp[:8]}-{secrets.token_hex(4)}"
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
        "nonce": contract["nonce"],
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
        "nonce": contract["nonce"],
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

            for other_fp, rec in records.items():
                if other_fp == fp or not isinstance(rec, dict):
                    continue
                if rec.get("card_key") == card_key and rec.get("status") in ("pending", "success"):
                    raise SystemExit(
                        f"[BLOCKED] G5 同卡已有活跃派发记录（other_fp={other_fp}, status={rec.get('status')}, "
                        f"agent={rec.get('agent')}, model={rec.get('model')}），禁止同卡异模双开；"
                        f"如需重派请先运行 --void {other_fp} --reason \"...\"。"
                    )

            history = list(existing.get("history", [])) if isinstance(existing, dict) else []
            if isinstance(existing, dict) and existing.get("status") in ("failure", "voided"):
                snap = {k: v for k, v in existing.items() if k != "history"}
                history.append(snap)

            new_rec: dict[str, Any] = {
                "fp": fp,
                "card_key": card_key,
                "card_id": card_id,
                "card_path": str(card_path),
                "workspace": str(ws),
                "exec_prompt_sha": contract["exec_prompt_sha"],
                "agent": agent,
                "model": model,
                "effort": effort,
                "route": route,
                "assistant": assistant,
                "worktree": worktree,
                "branch": branch,
                "round": round_num,
                "nonce": contract["nonce"],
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

        tx_res = update_ledger_atomic(paths["ledger"], _insert_pending)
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

        rel_card = card_path.relative_to(ws).as_posix()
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
                mcp_args["newWorktree"] = True
            if args.quiet == "true":
                mcp_args["quiet"] = True
            elif args.quiet == "false":
                mcp_args["quiet"] = False

            print(json.dumps({
                "ok": True,
                "action": "LOCKED_FOR_MCP",
                "fp": fp,
                "card_key": card_key,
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

            result = {
                "ok": True,
                "action": "DISPATCHED",
                "fp": fp,
                "card_key": card_key,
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


def _match_live_session(rec: dict[str, Any], sessions: list[Any]) -> str | None:
    client_ref = str(rec.get("client_ref") or "")
    card_id = str(rec.get("card_id") or "")
    agent = str(rec.get("agent") or "").lower()
    ws_norm = os.path.normcase(os.path.normpath(str(rec.get("workspace") or "")))
    started_dt = parse_iso(rec.get("started_at"))

    for sess in sessions:
        if not isinstance(sess, dict):
            continue
        skey = sess.get("sessionKey")
        if not isinstance(skey, str) or not skey.strip():
            continue
        # 1. Exact clientRef match (in dedicated field, preview, or title)
        haystack = " ".join(
            str(sess.get(k) or "") for k in ("clientRef", "preview", "title")
        )
        if client_ref and client_ref in haystack:
            return skey.strip()

        # 2. Fallback heuristic: matching workdir + agent + creation time window + card_id
        s_ws = os.path.normcase(os.path.normpath(str(sess.get("workdir") or "")))
        s_agent = str(sess.get("agent") or "").lower()
        if s_ws == ws_norm and (not agent or s_agent == agent):
            created_ms = sess.get("createdAt")
            if isinstance(created_ms, (int, float)) and started_dt is not None:
                s_dt = datetime.fromtimestamp(created_ms / 1000.0, tz=timezone.utc)
                delta = (s_dt - started_dt).total_seconds()
                if -15.0 <= delta <= 300.0 and card_id and card_id.lower() in haystack.lower():
                    return skey.strip()
    return None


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

        matched_key = _match_live_session(rec, sess_data)
        reconciled_at = utc_now_iso()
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
            is_terminal_rec = isinstance(rec, dict) and rec.get("status") in ("success", "failure", "voided")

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
    ap.add_argument("--mode", choices=("cli", "mcp-lock"), default=None,
                    help="Execution backend: cli (default at dispatch) or mcp-lock (return locked MCP contract).")
    ap.add_argument("--commit", action="store_true", help="Finalize mcp-lock pending record to success.")
    ap.add_argument("--fail", action="store_true", help="Finalize mcp-lock pending record to failure.")
    ap.add_argument("--fp", default=None, help="Dispatch fingerprint (used by --commit/--fail/--status/--reconcile).")
    ap.add_argument("--session-key", default=None, help="SessionKey returned by MCP prompt (for --commit).")
    ap.add_argument("--error", default=None, help="Failure reason (for --fail).")
    ap.add_argument("--status", action="store_true", help="Show ledger records and active lock files.")
    ap.add_argument("--reconcile", action="store_true", help="Reconcile pending records and reclaim orphan locks.")
    ap.add_argument("--force-reconcile", action="store_true", help="Force reconcile even if PID appears alive.")
    ap.add_argument("--void", default=None, metavar="FP", help="Manually void a ledger record (requires --reason).")
    ap.add_argument("--reason", default=None, help="Reason for --void.")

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
        bool(args.commit),
        bool(args.fail),
        bool(args.status),
        bool(args.reconcile),
        bool(args.void),
    ]
    if sum(actions) > 1:
        raise SystemExit("[ERROR] 操作模式互斥：--dry-run / --confirm-nonce / --commit / --fail / --status / --reconcile / --void 不可混用。")

    if args.status:
        return handle_status(args, paths)
    if args.reconcile:
        return handle_reconcile(args, paths)
    if args.void:
        return handle_void(args, paths)
    if args.commit:
        return handle_commit(args, paths)
    if args.fail:
        return handle_fail(args, paths)
    if args.confirm_nonce:
        return handle_confirm_dispatch(args, paths)

    # Default safe mode: always --dry-run (never open a window without --confirm-nonce)
    return handle_dry_run(args, paths)


if __name__ == "__main__":
    raise SystemExit(main())
