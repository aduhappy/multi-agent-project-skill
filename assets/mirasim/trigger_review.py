#!/usr/bin/env python3
"""Cross-workspace automatic independent review dispatcher for Mirasim.

Tri-track delivery (Mode A channel thread primary + Mode B new-window prompt fallback + Mode C MCP-lock):
  - Default `--mode auto`: posts in an isolated Mirasim chat thread (Mode A) to keep the
    workspace sidebar clean; if the host returns `chatOpen refused: unavailable`, seamlessly
    falls back to opening a cold-read review window via `ui-cli prompt` (Mode B) using the
    assistant's `prompt_fallback` (`agent`/`model`/`effort`) from `~/.mirasim/review-assistants.json`.
  - `--mode chat`: strictly uses Mode A (no fallback).
  - `--mode prompt`: directly uses Mode B (`ui-cli prompt`).
  - `--mode mcp-lock` (Mode C): validates all 6 safety gates, acquires `O_EXCL` lock
    `review_<fp>.lock` with `detached_hold=True` (`hold_ttl_sec`, default 600 s), writes
    `status="pending"` via ledger transaction lock, and returns a locked `mcp_payload`
    (`action="call", atom="prompt"`) so the controller can invoke Mirasim MCP directly,
    monitor progress, and finalize via `--commit` / `--fail`.

Operational & recovery commands (all atomic via `<state_path>.lock`):
  - `--commit --fp <FP> --session-key <KEY>`: transitions `pending` -> `success` and releases lock.
  - `--fail --fp <FP> --error "<REASON>"`: transitions `pending` -> `failure` and releases lock.
  - `--status [--card <CARD>] [--fp <FP>]`: inspects ledger records and active `review_*.lock` files.
  - `--reconcile [--force-reconcile] [--lease-sec <N>]`: protects active `detached_hold` within
    `hold_ttl_sec`; reconciles expired/dead `pending` against `ui-cli sessions --cwd <ws> --full`
    by `client_ref` (backfill `success` if live, `failure (reconciled_no_session)` if absent,
    keep `pending` if host unreachable) and reclaims orphan `review_*.lock` files.
  - `--void <FP> --reason "<说明>"`: transitions record to `voided`, preserves `history`, removes lock.

Safety gates enforced before delivery:
  1. Card status in `## 进度回写` must be `🟡待复核`.
  2. Card must contain an independent review prompt (`## 📋 独立复核...提示词`).
  3. Multi-line `check_handoff.py` gate: checks `<ws>/scripts/check_handoff.py`, or falls
     back to `<ws.parent>/scripts/check_handoff.py` when `<ws.parent>/AGENTS.md` exists,
     always running with `cwd=<ws>`.
  4. Multi-family set mutual exclusion (`detect_families() -> set[str]`, non-short-circuiting),
     hard block on empty or `UNKNOWN` families, and `/swarm` / member snapshot superset
     verification (`declared_exec_fams >= evidence_fams`).
  5. Atomic `O_EXCL` lock (`review_<fp>.lock`) + ledger-level `O_EXCL` transaction lock
     (`<state_path>.lock`: re-read -> merge single record -> `tmp + fsync + os.replace` ->
     unlock) prevents concurrent duplicate triggers AND prevents multi-card lost updates
     while allowing re-triggers after rework, failure, or `--void`.

Pure Python standard library; cross-platform (Windows / macOS / Linux); zero personal
hardcoding (all assistant mappings live in `~/.mirasim/review-assistants.json`).
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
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

DEFAULT_CONFIG_PATH = Path.home() / ".mirasim" / "review-assistants.json"
DEFAULT_STATE_PATH = Path.home() / ".mirasim" / "review-dispatcher-state.json"

FAMILY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Cognition", ("cognition", "swe-2", "swe2", "devin")),
    ("DeepSeek", ("deepseek",)),
    ("Google", ("google", "gemini", "antigravity")),
    ("OpenAI", ("openai", "codex", "gpt-", "gpt4", "gpt5", "gpt6", "o1-", "o3-", "o4-")),
    ("Anthropic", ("anthropic", "claude")),
    ("GLM", ("glm", "zhipu", "智谱", "zcode")),
    ("Moonshot", ("kimi", "moonshot")),
    ("Alibaba", ("qwen", "通义", "alibaba")),
    ("xAI", ("grok", "xai")),
    ("MiniMax", ("minimax",)),
    ("Xiaomi", ("mimo", "xiaomi")),
    ("Mistral", ("mistral", "mixtral")),
    ("Meta", ("llama", "meta-llama")),
    ("Cohere", ("cohere", "command-r")),
)

UNKNOWN_TOKENS: frozenset[str] = frozenset({
    "unknown",
    "unk",
    "未知",
    "待填",
    "tbd",
    "none",
    "null",
    "n/a",
    "na",
    "?",
    "空",
    "-",
    "--",
})

DEFAULT_PROSE_KEYWORDS: tuple[str, ...] = (
    "纯文本",
    "周报",
    "月报",
    "格式",
    "论文",
    "文档",
    "汇报",
    "prose",
    "report",
    "writing",
)

PROMPT_TEXT_MAX_CHARS = 3500
DEFAULT_HOLD_TTL_SEC = 600
DEFAULT_LEASE_SEC = 120
LEDGER_LOCK_TIMEOUT_SEC = 15.0
LEDGER_LOCK_STALE_SEC = 30.0
NON_REVIEW_STATUS_MARKERS: tuple[str, ...] = (
    "⬜",
    "⏳",
    "🔵",
    "✅",
    "⛔",
    "🗄️",
    "🟠",
    "可派",
    "执行中",
    "待收口",
    "已收口",
    "退回",
    "作废",
    "待裁定",
    "不是待复核",
    "非待复核",
    "未待复核",
)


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
                    f"[ERROR] 获取复核账本写锁超时（{lock_path}，timeout={timeout_sec}s），请检查异常持锁进程。"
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


def is_pending_review_status(status: str) -> bool:
    """Strictly require top-level status to be 🟡待复核 (optional trailing note, zero other states)."""
    clean = status.strip().strip("`*")
    if not clean:
        return False
    if "🟡" not in clean or "待复核" not in clean:
        return False
    if any(tok in clean for tok in NON_REVIEW_STATUS_MARKERS):
        return False
    return bool(re.match(r"^🟡\s*待复核(?:\s*(?:[（(][^）)]*[）)]|—.*|–.*|-.*))?$", clean))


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


def load_config(config_override: str | None = None) -> dict[str, Any]:
    if config_override:
        cfg_path = Path(config_override).expanduser()
    elif os.environ.get("MIRASIM_REVIEW_CONFIG"):
        cfg_path = Path(os.environ["MIRASIM_REVIEW_CONFIG"]).expanduser()
    else:
        cfg_path = DEFAULT_CONFIG_PATH

    if not cfg_path.is_file():
        raise SystemExit(
            f"[ERROR] 未找到外置复核助手配置文件：{cfg_path}\n"
            "请先复制 review-assistants.example.json 为 ~/.mirasim/review-assistants.json "
            "并填写你的 Mirasim 复核助手与模型映射（或用 --config 指定路径）。"
        )

    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"[ERROR] 解析复核助手配置失败（{cfg_path}）：{exc}") from exc

    if not isinstance(raw, dict) or not isinstance(raw.get("assistants"), dict) or not raw["assistants"]:
        raise SystemExit(f"[ERROR] 配置文件缺少有效的 assistants 映射：{cfg_path}")

    assistants: dict[str, dict[str, Any]] = {}
    aliases: dict[str, str] = {}
    custom_families: dict[str, str] = {}

    for key, item in raw["assistants"].items():
        if not isinstance(item, dict):
            continue
        aid = str(item.get("id") or key).strip()
        uid = str(item.get("uid") or f"ai-{aid}").strip()
        name = str(item.get("name") or aid).strip()
        family_raw = str(item.get("family") or "").strip()
        if not aid or not family_raw:
            raise SystemExit(f"[ERROR] 助手配置 {key!r} 缺少 id 或 family 字段。")
        family = normalize_family_token(family_raw, extra_families={family_raw.lower(): family_raw})
        if family == "UNKNOWN":
            raise SystemExit(f"[ERROR] 助手配置 {key!r} 的 family 无效：{family_raw!r}")
        custom_families[family.lower()] = family

        entry = {
            "id": aid,
            "uid": uid,
            "name": name,
            "family": family,
            "prompt_fallback": item.get("prompt_fallback") if isinstance(item.get("prompt_fallback"), dict) else {},
        }
        assistants[aid.lower()] = entry

        raw_aliases = list(item.get("aliases") or [])
        raw_aliases.extend([key, aid, uid, name])
        for al in raw_aliases:
            cleaned = clean_alias(str(al))
            if cleaned:
                aliases.setdefault(cleaned, aid.lower())

    default_order = raw.get("default_order") if isinstance(raw.get("default_order"), dict) else {}
    all_ids = list(assistants.keys())
    code_order = [str(x).lower() for x in (default_order.get("code_and_analysis") or all_ids) if str(x).lower() in assistants]
    prose_order = [str(x).lower() for x in (default_order.get("prose_and_report") or all_ids) if str(x).lower() in assistants]
    for aid in all_ids:
        if aid not in code_order:
            code_order.append(aid)
        if aid not in prose_order:
            prose_order.append(aid)

    prose_keywords = tuple(raw.get("prose_keywords") or DEFAULT_PROSE_KEYWORDS)

    return {
        "config_path": str(cfg_path),
        "default_port": int(raw.get("default_port") or 4970),
        "default_room": str(raw.get("default_room") or "general"),
        "assistants": assistants,
        "aliases": aliases,
        "custom_families": custom_families,
        "code_order": code_order,
        "prose_order": prose_order,
        "prose_keywords": prose_keywords,
    }


def clean_alias(raw: str | None) -> str:
    if not raw:
        return ""
    return raw.strip().lstrip("@").strip("`\"'“”()（）[]【】").lower()


def norm_reviewer(raw: str | None, cfg: dict[str, Any]) -> str | None:
    cleaned = clean_alias(raw)
    if not cleaned:
        return None
    return cfg["aliases"].get(cleaned)


def find_card(workspace: Path, card_id: str) -> Path:
    pattern = re.compile(rf"^{re.escape(card_id)}(?:[_\-\s\.]|$)", re.IGNORECASE)
    candidates: list[Path] = []
    search_dirs: list[Path] = [Path("文档") / "任务卡", Path("任务卡")]

    # Respect optional handoff_config.json docs_dir / cards_dir if present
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


def resolve_check_handoff(ws: Path) -> tuple[Path | None, str]:
    local_script = ws / "scripts" / "check_handoff.py"
    if local_script.is_file():
        return local_script, "local"
    parent_script = ws.parent / "scripts" / "check_handoff.py"
    parent_agents = ws.parent / "AGENTS.md"
    if parent_script.is_file() and parent_agents.is_file():
        return parent_script, "parent"
    return None, "missing"


def normalize_family_token(
    token: str,
    extra_families: dict[str, str] | None = None,
) -> str:
    cleaned = token.strip().strip("`\"'“”()（）[]【】").strip()
    if not cleaned:
        return "UNKNOWN"
    low = cleaned.lower()
    if low in UNKNOWN_TOKENS:
        return "UNKNOWN"
    for fam, keys in FAMILY_RULES:
        if any(k in low for k in keys):
            return fam
    if extra_families and low in extra_families:
        return extra_families[low]
    return "UNKNOWN"


def model_to_family(
    model_name: str,
    extra_families: dict[str, str] | None = None,
) -> str:
    if not model_name or not model_name.strip():
        return "UNKNOWN"
    return normalize_family_token(model_name, extra_families=extra_families)


def _split_family_expr(expr: str) -> list[str]:
    parts = re.split(r"[+＋、,，/;&|]+", expr)
    return [p.strip() for p in parts if p.strip()]


def detect_families(
    executor_line: str,
    extra_families: dict[str, str] | None = None,
) -> set[str]:
    """Extract ALL model families from the executor handoff line without short-circuiting."""
    if not executor_line or not executor_line.strip():
        return set()

    # 1. Explicit `家族：【...】` or `家族：[...]`
    m_br = re.search(r"家族[：:\s]*[【\[]([^】\]]*)[】\]]", executor_line)
    if m_br:
        inner = m_br.group(1).strip()
        if not inner:
            return set()
        tokens = _split_family_expr(inner)
        return {normalize_family_token(tok, extra_families) for tok in tokens} if tokens else set()

    # 2. Explicit `家族：...` or `家族 ...` without brackets (allow `/` inside multi-family exprs,
    #    stopping only at field separators or `/ <field>:` / `/ YYYY-MM-DD`)
    m_plain = re.search(
        r"家族[：:\s]+((?:(?!/\s*(?:[\u4e00-\u9fffA-Za-z_]+\s*[：:]|\d{4}-\d{2}-\d{2}))[^｜|；;\r\n）\)])+)",
        executor_line,
    )
    if m_plain:
        inner = m_plain.group(1).strip()
        if not inner:
            return set()
        tokens = _split_family_expr(inner)
        return {normalize_family_token(tok, extra_families) for tok in tokens} if tokens else set()

    # 3. Bracketed family slot without `家族` prefix (e.g., `｜【Google+Anthropic】｜`)
    bracket_fams: set[str] = set()
    for m_any in re.finditer(r"[【\[]([^】\]]+)[】\]]", executor_line):
        inner = m_any.group(1).strip()
        tokens = _split_family_expr(inner)
        if not tokens:
            continue
        mapped = [normalize_family_token(tok, extra_families) for tok in tokens]
        # Accept bracket if every token resolves cleanly OR explicitly says UNKNOWN
        if all(
            (m != "UNKNOWN") or (tok.strip().lower() in UNKNOWN_TOKENS)
            for tok, m in zip(tokens, mapped)
        ):
            bracket_fams.update(mapped)
    if bracket_fams:
        return bracket_fams

    # 4. Fallback: non-short-circuit scan of entire executor line
    low = executor_line.lower()
    found: set[str] = set()
    for fam, keys in FAMILY_RULES:
        if any(k in low for k in keys):
            found.add(fam)
    if extra_families:
        for k, fam in extra_families.items():
            if k and k in low:
                found.add(fam)
    if re.search(r"\bunknown\b|未知|待填", low):
        found.add("UNKNOWN")
    return found


def extract_snapshot_ref(executor_line: str) -> str | None:
    m = re.search(
        r"(?:Swarm快照|成员快照|模型快照|swarm_snapshot|member_snapshot|snapshot)"
        r"[：:\s]*[`\"'「【\[]?([^｜|；;）\)\r\n`\"'」】\]]+)[`\"'」】\]]?",
        executor_line,
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    val = m.group(1).strip().strip("`\"'“”()（）[]【】")
    return val if val else None


def is_swarm_execution(executor_line: str) -> bool:
    return bool(re.search(r"(?:/swarm\b|\bswarm\b|蜂群)", executor_line, flags=re.IGNORECASE))


def resolve_snapshot_path(ws: Path, card_path: Path, ref: str) -> Path | None:
    raw = Path(ref).expanduser()
    if raw.is_absolute():
        return raw if raw.is_file() else None
    for base in (ws, card_path.parent, ws.parent):
        cand = base / raw
        if cand.is_file():
            return cand
    return None


def verify_snapshot_evidence(
    ws: Path,
    card_path: Path,
    executor_line: str,
    declared_fams: set[str],
    extra_families: dict[str, str] | None = None,
) -> tuple[set[str], dict[str, Any]]:
    """Verify member/swarm snapshot if registered or required by `/swarm`.

    Enforces `declared_exec_fams >= evidence_fams` and hard-blocks missing/invalid snapshots
    or unrecognized (`UNKNOWN`) models.
    """
    snap_ref = extract_snapshot_ref(executor_line)
    swarm_flag = is_swarm_execution(executor_line)

    if not snap_ref:
        if swarm_flag:
            raise SystemExit(
                "[BLOCKED] 执行方行标注为 /swarm 执行，但未登记「Swarm快照/成员快照」文件路径，"
                "无法开展机器证据超集核验，拒绝触发复核。"
            )
        return set(), {"required": False, "verified": False, "path": None, "members": []}

    snap_path = resolve_snapshot_path(ws, card_path, snap_ref)
    if snap_path is None:
        raise SystemExit(f"[BLOCKED] 执行方登记的快照文件不存在：{snap_ref!r}")

    try:
        data = json.loads(snap_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"[BLOCKED] 快照文件 JSON 解析失败（{snap_path}）：{exc}") from exc

    if not isinstance(data, dict):
        raise SystemExit(f"[BLOCKED] 快照文件顶层必须为 JSON 对象：{snap_path}")

    members = data.get("members")
    if members is None:
        members = data.get("workers")
    if not isinstance(members, list) or len(members) == 0:
        raise SystemExit(f"[BLOCKED] 快照文件缺少非空 members 列表：{snap_path}")

    evidence_fams: set[str] = set()
    member_evidence: list[dict[str, str]] = []
    unknown_items: list[str] = []

    coord_model = data.get("coordinator_model")
    if isinstance(coord_model, str) and coord_model.strip():
        cfam = model_to_family(coord_model, extra_families)
        evidence_fams.add(cfam)
        member_evidence.append({"name": "coordinator", "model": coord_model, "family": cfam})
        if cfam == "UNKNOWN":
            unknown_items.append(f"coordinator({coord_model})")

    coord_fam_raw = data.get("coordinator_family")
    if isinstance(coord_fam_raw, str) and coord_fam_raw.strip():
        cfam2 = normalize_family_token(coord_fam_raw, extra_families)
        evidence_fams.add(cfam2)
        if cfam2 == "UNKNOWN":
            unknown_items.append(f"coordinator_family({coord_fam_raw})")

    for idx, mem in enumerate(members):
        if not isinstance(mem, dict):
            unknown_items.append(f"member[{idx}](non-dict)")
            evidence_fams.add("UNKNOWN")
            continue
        m_name = str(mem.get("name") or f"member-{idx}")
        m_model = str(mem.get("model") or "").strip()
        m_fam_decl = str(mem.get("family") or "").strip()

        if m_model:
            derived = model_to_family(m_model, extra_families)
            evidence_fams.add(derived)
            member_evidence.append({"name": m_name, "model": m_model, "family": derived})
            if derived == "UNKNOWN":
                unknown_items.append(f"{m_name}({m_model})")
            if m_fam_decl:
                norm_decl = normalize_family_token(m_fam_decl, extra_families)
                evidence_fams.add(norm_decl)
                if norm_decl == "UNKNOWN":
                    unknown_items.append(f"{m_name}.family({m_fam_decl})")
        elif m_fam_decl:
            norm_decl = normalize_family_token(m_fam_decl, extra_families)
            evidence_fams.add(norm_decl)
            member_evidence.append({"name": m_name, "model": "", "family": norm_decl})
            if norm_decl == "UNKNOWN":
                unknown_items.append(f"{m_name}.family({m_fam_decl})")
        else:
            evidence_fams.add("UNKNOWN")
            unknown_items.append(f"{m_name}(missing model/family)")

    if unknown_items or "UNKNOWN" in evidence_fams:
        raise SystemExit(
            f"[BLOCKED] 快照文件含无法识别的模型或 UNKNOWN 家族：{', '.join(unknown_items)}（{snap_path}）"
        )

    missing = evidence_fams - declared_fams
    if missing:
        offenders = [
            f"{m['name']}({m['model']}->{m['family']})"
            for m in member_evidence
            if m["family"] in missing
        ]
        raise SystemExit(
            "[BLOCKED] 快照超集核验失败（declared_exec_fams < evidence_fams）："
            f"执行方行漏报家族 {sorted(missing)}；证据成员：{', '.join(offenders) or '见快照'}"
        )

    return evidence_fams, {
        "required": True,
        "verified": True,
        "path": str(snap_path),
        "members": member_evidence,
    }


def _lex_markdown_lines(text: str, *, keep_fences: bool) -> list[str]:
    """Finite-state lexer stripping HTML comments, type-1 raw HTML blocks, and optionally fenced code blocks (1:1 lines).

    Handles:
      - CommonMark fenced code blocks (backtick 3+ / tilde 3+, max 3 leading spaces `^ {0,3}` for open/close):
        `<!--`, `-->`, and `<script>` inside fences are plain code text and NEVER toggle comment/HTML block state.
      - CommonMark type-1 raw HTML blocks (`<script>`, `<style>`, `<pre>`, `<textarea>`, max 3 leading spaces)
        through matching closing tag `</tag>` or EOF.
      - Single-line, multi-line, cross-section, and unclosed (to-EOF) `<!-- ... -->` HTML comments outside fences.
      - Inline backtick code spans (e.g. `` `<!--` ``) respecting odd-backslash escapes (`\\`` is literal, not a code span).
      - Always returns the exact same number of lines as `text.splitlines()` to preserve line alignment.
    """
    lines = text.splitlines()
    out: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    in_comment = False
    in_html_block_tag: str | None = None

    for line in lines:
        if in_fence:
            m_close = re.match(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line)
            if m_close:
                in_fence = False
                fence_char = ""
                fence_len = 0
            out.append(line if keep_fences else "")
            continue

        if in_html_block_tag is not None:
            if re.search(rf"</{in_html_block_tag}[ \t]*>", line, flags=re.IGNORECASE):
                in_html_block_tag = None
            out.append("")
            continue

        if not in_comment:
            m_open = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
            if m_open:
                f_tok = m_open.group(1)
                f_rest = m_open.group(2)
                # CommonMark: backtick fence info string cannot contain backticks (prevents ```inline``` false open)
                if not (f_tok[0] == "`" and "`" in f_rest):
                    in_fence = True
                    fence_char = f_tok[0]
                    fence_len = len(f_tok)
                    out.append(line if keep_fences else "")
                    continue

            m_html1 = re.match(r"^ {0,3}<(script|style|pre|textarea)(?:[ \t>]|$)", line, flags=re.IGNORECASE)
            if m_html1:
                tag = m_html1.group(1).lower()
                if not re.search(rf"</{tag}[ \t]*>", line[m_html1.end():], flags=re.IGNORECASE):
                    in_html_block_tag = tag
                out.append("")
                continue

        buf: list[str] = []
        n = len(line)
        pos = 0
        while pos < n:
            if in_comment:
                close_idx = line.find("-->", pos)
                if close_idx == -1:
                    break
                in_comment = False
                pos = close_idx + 3
                continue

            ch = line[pos]
            if ch == "`":
                # CommonMark: odd count of preceding backslashes escapes the opening backtick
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
                continue

            if line.startswith("<!--", pos):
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
                    in_comment = True
                    break
                continue

            buf.append(ch)
            pos += 1

        out.append("".join(buf))

    return out


def strip_fenced_and_html_comments(text: str) -> str:
    """Return visible Markdown with all fenced code blocks and HTML comments replaced by empty placeholders (1:1 lines)."""
    return "\n".join(_lex_markdown_lines(text, keep_fences=False))


def strip_html_comments_keep_fences(text: str) -> str:
    """Return Markdown with HTML comments stripped outside fences while preserving fenced code blocks (1:1 lines)."""
    return "\n".join(_lex_markdown_lines(text, keep_fences=True))


def strip_fenced_code_blocks(text: str) -> str:
    """Backward-compatible helper returning visible Markdown without fenced code blocks or HTML comments."""
    return strip_fenced_and_html_comments(text)


def extract_review_prompt(text: str) -> str | None:
    """Locate `## 📋 独立复核…提示词` ONLY in visible Markdown (skipping fences & HTML comments), then extract body."""
    visible_lines = _lex_markdown_lines(text, keep_fences=False)
    no_comment_lines = _lex_markdown_lines(text, keep_fences=True)

    start_idx: int | None = None
    for i, vline in enumerate(visible_lines):
        if re.match(r"^##[ \t]*📋[ \t]*独立复核[^\r\n]*提示词", vline):
            start_idx = i
            break
    if start_idx is None:
        return None

    end_idx = len(visible_lines)
    for j in range(start_idx + 1, len(visible_lines)):
        if re.match(r"^#{1,2}[ \t]+", visible_lines[j]):
            end_idx = j
            break

    block = "\n".join(no_comment_lines[start_idx + 1 : end_idx])
    fence = re.search(r"(`{3,4})[^\r\n]*\r?\n(.*?)\r?\n\1", block, flags=re.DOTALL)
    if fence:
        inner = fence.group(2).strip()
        return inner if inner else None
    cleaned = block.strip()
    return cleaned if cleaned else None


def choose_reviewer(
    cli_reviewer: str | None,
    card_override: str | None,
    product_type: str,
    effective_exec_fams: set[str],
    cfg: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    exec_fams_lower = {f.lower() for f in effective_exec_fams}
    assistants = cfg["assistants"]
    avail_names = " / ".join(f"{v['id']}({v['name']})" for v in assistants.values())

    explicit = norm_reviewer(cli_reviewer, cfg)
    source = "cli(--reviewer)"
    if cli_reviewer and not explicit:
        raise SystemExit(f"[ERROR] 无法识别 --reviewer={cli_reviewer!r}，当前配置可选：{avail_names}。")

    if not explicit and card_override:
        explicit = norm_reviewer(card_override, cfg)
        source = "card(指定复核助手)"
        if not explicit:
            raise SystemExit(f"[ERROR] 卡头「指定复核助手」无法识别：{card_override!r}，当前配置可选：{avail_names}。")

    if explicit:
        chosen = assistants[explicit]
        if chosen["family"].lower() in exec_fams_lower:
            raise SystemExit(
                f"[BLOCKED] 家族互斥拦阻：执行方参与家族集合为 {sorted(effective_exec_fams)}，"
                f"与指定复核助手 {chosen['name']}({chosen['family']}) 发生家族碰撞！"
            )
        return chosen, source

    is_prose = any(h in product_type for h in cfg["prose_keywords"])
    order = cfg["prose_order"] if is_prose else cfg["code_order"]
    for key in order:
        cand = assistants[key]
        if cand["family"].lower() not in exec_fams_lower:
            return cand, f"auto({product_type or 'default'})"

    raise SystemExit(
        f"[BLOCKED] 当前配置中没有与执行方家族集合 {sorted(effective_exec_fams)} 互斥的复核助手。"
    )


def extract_progress_section_fields(text: str) -> tuple[str, str]:
    """Strictly extract `- 状态：` and `- 执行方：` ONLY from the unique visible `## 进度回写` section.

    Hard-blocks on:
      - Fenced code block & HTML comment spoofing (unified FSM pre-pass `strip_fenced_and_html_comments`
        runs BEFORE heading counting, section slicing, and line-level field parsing)
      - Missing or duplicate/nested `进度回写` headings anywhere in visible Markdown (count != 1)
      - Cross-line continuation (`- 状态：\\n🟡待复核` or `- 执行方：\\n...` — strictly single-line `[ \\t]*`)
      - Missing, duplicate, or empty `- 状态：` / `- 执行方：` inside the section
    """
    # Unified lexical cleaning BEFORE heading counting, slicing, or field parsing
    visible_lines = strip_fenced_and_html_comments(text).splitlines()

    # Pass 1: find EVERY visible `进度回写` heading (levels 2..6)
    progress_headings: list[tuple[int, int, str]] = []  # (line_idx, level, title)
    for idx, line in enumerate(visible_lines):
        m_head = re.match(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$", line)
        if m_head:
            level = len(m_head.group(1))
            title = m_head.group(2).strip()
            if level >= 2 and re.match(r"^进度回写(?:\b|[ \t]|$|[（(：:])", title):
                progress_headings.append((idx, level, title))

    if len(progress_headings) == 0:
        raise SystemExit("[BLOCKED] 任务卡缺少「## 进度回写」章节，拒绝触发复核。")
    if len(progress_headings) > 1:
        raise SystemExit(
            f"[BLOCKED] 任务卡存在 {len(progress_headings)} 个「进度回写」标题（含重复或嵌套同名标题），存在二义性，拒绝触发复核。"
        )

    sec_start_idx, sec_level, _sec_title = progress_headings[0]
    if sec_level not in (2, 3):
        raise SystemExit(
            f"[BLOCKED] 「进度回写」标题层级非法（level={sec_level}，仅允许 ## 或 ###），拒绝触发复核。"
        )

    # Pass 2: slice visible lines strictly between this unique heading and the next heading with level <= sec_level
    section_lines: list[str] = []
    for line in visible_lines[sec_start_idx + 1:]:
        m_head = re.match(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$", line)
        if m_head and len(m_head.group(1)) <= sec_level:
            break
        section_lines.append(line)

    # Pass 3: strict single-line scan (NEVER `\s*` across newlines!)
    status_matches: list[str] = []
    exec_matches: list[str] = []
    for raw_line in section_lines:
        m_st = re.match(r"^-[ \t]+状态[：:][ \t]*(.*)$", raw_line)
        if m_st:
            status_matches.append(m_st.group(1).strip(" \t"))
            continue
        m_ex = re.match(r"^-[ \t]+执行方[：:][ \t]*(.*)$", raw_line)
        if m_ex:
            exec_matches.append(m_ex.group(1).strip(" \t"))

    if len(status_matches) == 0:
        raise SystemExit("[BLOCKED] 「## 进度回写」章节缺少「- 状态：」行，拒绝触发复核。")
    if len(status_matches) > 1:
        raise SystemExit(
            f"[BLOCKED] 「## 进度回写」章节存在多行「- 状态：」定义（共 {len(status_matches)} 行），拒绝触发复核。"
        )
    status = status_matches[0]
    if not status:
        raise SystemExit("[BLOCKED] 「## 进度回写」章节的「- 状态：」为空（禁止跨行补值），拒绝触发复核。")

    if len(exec_matches) == 0:
        raise SystemExit("[BLOCKED] 「## 进度回写」章节缺少「- 执行方：」行，拒绝触发复核。")
    if len(exec_matches) > 1:
        raise SystemExit(
            f"[BLOCKED] 「## 进度回写」章节存在多行「- 执行方：」定义（共 {len(exec_matches)} 行），拒绝触发复核。"
        )
    exec_line = exec_matches[0]
    if not exec_line:
        raise SystemExit("[BLOCKED] 「## 进度回写」章节的「- 执行方：」为空（禁止跨行补值），拒绝触发复核。")

    return status, exec_line


def load_state(state_path: Path, *, strict: bool = False) -> dict[str, Any]:
    if not state_path.is_file():
        return {"triggered": {}}
    last_err: Exception | None = None
    for attempt in range(10):
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                triggered = data.get("triggered")
                if not isinstance(triggered, dict):
                    if strict:
                        raise SystemExit(
                            f"[ERROR] 复核账本 schema 非法（缺少 dict 类型的 triggered 字段）：{state_path}"
                        )
                    data["triggered"] = {}
                elif strict:
                    for rec_k, rec_v in triggered.items():
                        if not isinstance(rec_v, dict):
                            raise SystemExit(
                                f"[ERROR] 复核账本记录 schema 非法（fp={rec_k!r} 非对象）：{state_path}"
                            )
                        if "status" in rec_v and not isinstance(rec_v["status"], str):
                            raise SystemExit(
                                f"[ERROR] 复核账本记录 schema 非法（fp={rec_k!r} 的 status 非字符串）：{state_path}"
                            )
                        if rec_v.get("status") == "pending":
                            ws_v = rec_v.get("workspace")
                            if not isinstance(ws_v, str) or not ws_v.strip():
                                raise SystemExit(
                                    f"[ERROR] 复核账本 pending 记录 schema 非法（fp={rec_k!r} 缺少有效 workspace）：{state_path}"
                                )
                            if "detached_hold" in rec_v and not isinstance(rec_v["detached_hold"], bool):
                                raise SystemExit(
                                    f"[ERROR] 复核账本 pending 记录 schema 非法（fp={rec_k!r} 的 detached_hold 非布尔）：{state_path}"
                                )
                            if "client_ref" in rec_v and rec_v["client_ref"] is not None and not isinstance(rec_v["client_ref"], str):
                                raise SystemExit(
                                    f"[ERROR] 复核账本 pending 记录 schema 非法（fp={rec_k!r} 的 client_ref 非字符串）：{state_path}"
                                )
                            if "started_at" in rec_v and rec_v["started_at"] is not None:
                                if not isinstance(rec_v["started_at"], str) or parse_iso(rec_v["started_at"]) is None:
                                    raise SystemExit(
                                        f"[ERROR] 复核账本 pending 记录 schema 非法（fp={rec_k!r} 的 started_at 非合法 ISO 时间）：{state_path}"
                                    )
                            if "hold_ttl_sec" in rec_v and rec_v["hold_ttl_sec"] is not None:
                                ttl_v = rec_v["hold_ttl_sec"]
                                if isinstance(ttl_v, bool) or not isinstance(ttl_v, (int, float)) or ttl_v < 0:
                                    raise SystemExit(
                                        f"[ERROR] 复核账本 pending 记录 schema 非法（fp={rec_k!r} 的 hold_ttl_sec 非非负数字）：{state_path}"
                                    )
                            if "hold_expires_at" in rec_v and rec_v["hold_expires_at"] is not None:
                                exp_v = rec_v["hold_expires_at"]
                                if not isinstance(exp_v, str) or parse_iso(exp_v) is None:
                                    raise SystemExit(
                                        f"[ERROR] 复核账本 pending 记录 schema 非法（fp={rec_k!r} 的 hold_expires_at 非合法 ISO 时间）：{state_path}"
                                    )
                return data
            if strict:
                raise SystemExit(f"[ERROR] 复核账本文件顶层非 JSON 对象：{state_path}")
            return {"triggered": {}}
        except SystemExit:
            raise
        except PermissionError as exc:
            last_err = exc
            time.sleep(0.01 * (attempt + 1))
        except Exception as exc:
            if strict:
                raise SystemExit(f"[ERROR] 复核账本读取或解析失败（{state_path}）：{exc}") from exc
            return {"triggered": {}}
    if strict and last_err is not None:
        raise SystemExit(f"[ERROR] 复核账本读取失败（{state_path}）：{last_err}") from last_err
    return {"triggered": {}}


def update_ledger_atomic(
    state_path: Path,
    mutator: Callable[[dict[str, Any]], tuple[bool, Any]],
) -> Any:
    """Serialize shared review ledger read-modify-write under an O_EXCL lock (<state_path>.lock)."""
    lock_path = Path(f"{state_path}.lock")
    token = acquire_retry_excl_lock(lock_path, kind="review_ledger")
    try:
        state = load_state(state_path, strict=True)
        changed, result = mutator(state)
        if changed:
            atomic_write_json(state_path, state)
        return result
    finally:
        release_retry_excl_lock(lock_path, token)


def parse_json_output(stdout: str) -> dict[str, Any] | None:
    out_text = stdout.strip()
    if not out_text:
        return None
    j_idx = out_text.find("{")
    if j_idx < 0:
        return None
    try:
        parsed = json.loads(out_text[j_idx:])
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except Exception:
        return {"raw": out_text}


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
    parsed = parse_json_any(proc.stdout)
    return proc.returncode, parsed, proc.stdout.strip(), proc.stderr.strip()


def extract_seq(post_json: dict[str, Any] | None) -> int | None:
    if not isinstance(post_json, dict):
        return None
    seq = post_json.get("seq")
    if isinstance(seq, int):
        return seq
    addr = post_json.get("address")
    if isinstance(addr, str):
        m = re.search(r"#(\d+)$", addr)
        if m:
            return int(m.group(1))
    return None


def is_chat_unavailable(stdout: str, stderr: str) -> bool:
    combined = f"{stdout}\n{stderr}".lower()
    if "chatopen refused" in combined and "unavailable" in combined:
        return True
    if "refused: unavailable" in combined:
        return True
    if "chat" in combined and "unavailable" in combined and "refused" in combined:
        return True
    return False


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
        raise SystemExit(
            f"[BLOCKED] 并发触发拦截：原子锁已存在 {lock_path}（{existing or '内容不可读'}）。"
        )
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


def remove_lock_if_matches(
    lock_path: Path,
    expected_fp: str | None = None,
    expected_pid: int | None = None,
) -> bool:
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


def release_lock_safely(lock_path: Path, expected_pid: int, expected_fp: str | None = None) -> None:
    try:
        remove_lock_if_matches(lock_path, expected_fp=expected_fp, expected_pid=expected_pid)
    except OSError:
        pass


def build_prompt_mode_text(
    ws: Path,
    card_path: Path,
    rel_card: str,
    card_id: str,
    exec_fams_label: str,
    chosen: dict[str, Any],
    review_prompt: str,
) -> str:
    header = (
        f"任务卡路径：{card_path}\n"
        f"工作区：{ws}（相对路径：{rel_card}）\n"
        f"请作为【{card_id}】跨家族独立复核方（执行方家族：{exec_fams_label} → "
        f"复核方：{chosen['name']}/{chosen['family']}），严格按工作区 AGENTS.md、"
        f"协作规矩及卡面「独立复核提示词」执行只读独立复核。\n\n"
    )
    candidate = header + review_prompt
    if len(candidate) <= PROMPT_TEXT_MAX_CHARS:
        return candidate
    return (
        header
        + "卡面「独立复核提示词」篇幅较长，请先冷读交付物，再读取上述任务卡绝对路径中的"
        "「## 📋 独立复核…提示词」全文严格逐项核验。"
    )


def build_mcp_review_prompt(
    ws: Path,
    card_path: Path,
    rel_card: str,
    card_id: str,
    exec_fams_label: str,
    chosen: dict[str, Any],
    review_prompt: str,
    client_ref: str,
) -> str:
    return (
        f"[review_ref:{client_ref}]\n"
        f"任务卡路径：{card_path}\n"
        f"工作区：{ws}（相对路径：{rel_card}）\n"
        f"请作为【{card_id}】跨家族独立复核方（执行方家族：{exec_fams_label} → "
        f"复核方：{chosen['name']}/{chosen['family']}），严格按工作区 AGENTS.md、"
        f"协作规矩及以下卡面「独立复核提示词」执行零历史上下文的只读独立复核。\n\n"
        f"{review_prompt}"
    )


def build_mcp_prompt_args(
    ws: Path,
    chosen: dict[str, Any],
    client_ref: str,
    prompt_text: str,
    quiet_opt: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    fb = chosen.get("prompt_fallback") or {}
    fb_agent = fb.get("agent")
    fb_model = fb.get("model")
    fb_effort = fb.get("effort")
    fb_route = fb.get("route")
    fb_assistant = fb.get("assistant")
    has_use_assistant_key = "use_assistant" in fb
    fb_use_assistant = bool(fb.get("use_assistant", False))

    if not fb_agent and not fb_assistant:
        raise SystemExit(
            f"[BLOCKED] 复核助手 {chosen['id']} 缺少 prompt_fallback.agent 或 assistant 配置，"
            "无法构建 --mode mcp-lock 的 MCP 派审载荷。"
        )

    mcp_args: dict[str, Any] = {
        "sessionKey": None,
        "clientRef": client_ref,
        "workdir": str(ws),
    }
    if fb_agent:
        mcp_args["agent"] = str(fb_agent)
    if fb_model:
        mcp_args["model"] = str(fb_model)
    if fb_effort:
        mcp_args["effort"] = str(fb_effort)
    if fb_route:
        mcp_args["route"] = str(fb_route)
    if fb_assistant and (fb_use_assistant or not fb_agent or not has_use_assistant_key):
        mcp_args["assistant"] = str(fb_assistant)
    if quiet_opt == "true":
        mcp_args["quiet"] = True
    elif quiet_opt == "false":
        mcp_args["quiet"] = False
    mcp_args["prompt"] = prompt_text

    target_meta = {
        "agent": str(fb_agent) if fb_agent else None,
        "model": str(fb_model) if fb_model else None,
        "effort": str(fb_effort) if fb_effort else None,
        "route": str(fb_route) if fb_route else None,
        "assistant": mcp_args.get("assistant"),
    }
    return mcp_args, target_meta


def dispatch_via_chat(
    mirasim_cmd: list[str],
    port: int,
    room: str,
    use_thread: bool,
    root_message: str,
    message: str,
    chosen: dict[str, Any],
) -> tuple[bool, dict[str, Any]]:
    root_json = None
    thread_seq = None

    if use_thread:
        root_proc = subprocess.run(
            [*mirasim_cmd, "ui-cli", "--port", str(port), "chat", "post", room, "-"],
            input=root_message,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if root_proc.returncode != 0:
            if is_chat_unavailable(root_proc.stdout, root_proc.stderr):
                return False, {
                    "unavailable": True,
                    "stdout": root_proc.stdout.strip(),
                    "stderr": root_proc.stderr.strip(),
                    "returncode": root_proc.returncode,
                }
            return False, {
                "unavailable": False,
                "stage": "root_post",
                "stdout": root_proc.stdout.strip(),
                "stderr": root_proc.stderr.strip(),
                "returncode": root_proc.returncode,
            }
        root_json = parse_json_output(root_proc.stdout)
        thread_seq = extract_seq(root_json)
        if thread_seq is None:
            return False, {
                "unavailable": False,
                "stage": "root_seq_parse",
                "stdout": root_proc.stdout.strip(),
                "stderr": root_proc.stderr.strip(),
                "returncode": 1,
            }

    post_cmd = [*mirasim_cmd, "ui-cli", "--port", str(port), "chat", "post", room, "-"]
    if thread_seq is not None:
        post_cmd.extend(["--thread", str(thread_seq)])
    post_cmd.extend(["--mention", chosen["uid"]])

    post_proc = subprocess.run(
        post_cmd,
        input=message,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if post_proc.returncode != 0:
        if is_chat_unavailable(post_proc.stdout, post_proc.stderr):
            return False, {
                "unavailable": True,
                "stdout": post_proc.stdout.strip(),
                "stderr": post_proc.stderr.strip(),
                "returncode": post_proc.returncode,
            }
        return False, {
            "unavailable": False,
            "stage": "mention_post",
            "stdout": post_proc.stdout.strip(),
            "stderr": post_proc.stderr.strip(),
            "returncode": post_proc.returncode,
        }

    post_json = parse_json_output(post_proc.stdout)
    return True, {
        "root_post_result": root_json,
        "thread": thread_seq,
        "post_result": post_json,
    }


def dispatch_via_prompt(
    mirasim_cmd: list[str],
    port: int,
    ws: Path,
    timeout_ms: int,
    quiet_opt: str,
    prompt_text: str,
    chosen: dict[str, Any],
) -> tuple[bool, dict[str, Any]]:
    fb = chosen.get("prompt_fallback") or {}
    agent = fb.get("agent")
    model = fb.get("model")
    effort = fb.get("effort")
    route = fb.get("route")
    assistant = fb.get("assistant")
    use_assistant = bool(fb.get("use_assistant", False))

    if not agent and not assistant:
        return False, {
            "stage": "config",
            "stderr": f"助手 {chosen['id']} 缺少 prompt_fallback.agent 或 assistant 配置，无法降级新窗口 prompt。",
            "returncode": 2,
        }

    cmd = [
        *mirasim_cmd,
        "ui-cli",
        "--port",
        str(port),
        "prompt",
        "--cwd",
        str(ws),
        "--timeout",
        str(timeout_ms),
    ]
    if agent:
        cmd.extend(["--agent", str(agent)])
    if model:
        cmd.extend(["--model", str(model)])
    if effort:
        cmd.extend(["--effort", str(effort)])
    if route:
        cmd.extend(["--route", str(route)])
    if assistant and (use_assistant or not agent):
        cmd.extend(["--assistant", str(assistant)])
    if quiet_opt == "true":
        cmd.append("--quiet")
    elif quiet_opt == "false":
        cmd.extend(["--quiet", "false"])
    cmd.extend(["--text", prompt_text])

    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    parsed = parse_json_output(proc.stdout)
    session_key = parsed.get("sessionKey") if isinstance(parsed, dict) else None
    if proc.returncode != 0 or not session_key:
        return False, {
            "stage": "prompt_dispatch",
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
            "returncode": proc.returncode,
            "parsed": parsed,
        }

    return True, {
        "sessionKey": session_key,
        "prompt_result": parsed,
        "fallback_target": {
            "agent": agent,
            "model": model,
            "effort": effort,
            "route": route,
        },
    }


def resolve_ops_port(args: argparse.Namespace) -> int:
    if args.port is not None:
        return int(args.port)
    cfg_candidate: Path | None = None
    if args.config:
        cfg_candidate = Path(args.config).expanduser()
    elif os.environ.get("MIRASIM_REVIEW_CONFIG"):
        cfg_candidate = Path(os.environ["MIRASIM_REVIEW_CONFIG"]).expanduser()
    elif DEFAULT_CONFIG_PATH.is_file():
        cfg_candidate = DEFAULT_CONFIG_PATH
    if cfg_candidate and cfg_candidate.is_file():
        try:
            raw = json.loads(cfg_candidate.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("default_port"):
                return int(raw["default_port"])
        except Exception:
            pass
    return 4970


def handle_commit(args: argparse.Namespace, state_path: Path, locks_dir: Path) -> int:
    if not args.fp or not args.session_key or not args.session_key.strip():
        raise SystemExit("[ERROR] --commit 需要 --fp 与非空 --session-key 参数。")
    fp = args.fp.strip()
    clean_skey = args.session_key.strip()

    def _commit_tx(cur_state: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        triggered = cur_state.setdefault("triggered", {})
        rec = triggered.get(fp)
        if not isinstance(rec, dict):
            raise SystemExit(f"[ERROR] 复核账本中未找到 fp={fp}。")
        cur_status = rec.get("status", "success")
        if cur_status != "pending":
            raise SystemExit(
                f"[BLOCKED] 复核记录 fp={fp} 当前状态为 {cur_status!r}，仅 pending 可 --commit。"
            )
        committed_at = utc_now_iso()
        rec["status"] = "success"
        rec["delivery_mode"] = rec.get("delivery_mode") or rec.get("mode") or "mcp-lock"
        rec["sessionKey"] = clean_skey
        rec["committed_at"] = committed_at
        rec["ts"] = committed_at
        return True, dict(rec)

    rec = update_ledger_atomic(state_path, _commit_tx)
    lock_removed = remove_lock_if_matches(locks_dir / f"review_{fp}.lock", expected_fp=fp)

    print(json.dumps({
        "ok": True,
        "action": "COMMITTED",
        "fp": fp,
        "sessionKey": rec["sessionKey"],
        "committed_at": rec["committed_at"],
        "lock_removed": lock_removed,
    }, ensure_ascii=False, indent=2))
    return 0


def handle_fail(args: argparse.Namespace, state_path: Path, locks_dir: Path) -> int:
    if not args.fp:
        raise SystemExit("[ERROR] --fail 需要 --fp 参数。")
    fp = args.fp.strip()
    err_msg = (args.error or "marked failed by caller").strip()

    def _fail_tx(cur_state: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        triggered = cur_state.setdefault("triggered", {})
        rec = triggered.get(fp)
        if not isinstance(rec, dict):
            raise SystemExit(f"[ERROR] 复核账本中未找到 fp={fp}。")
        cur_status = rec.get("status", "success")
        if cur_status != "pending":
            raise SystemExit(
                f"[BLOCKED] 复核记录 fp={fp} 当前状态为 {cur_status!r}，仅 pending 可 --fail。"
            )
        failed_at = utc_now_iso()
        rec["status"] = "failure"
        rec["delivery_mode"] = rec.get("delivery_mode") or rec.get("mode") or "mcp-lock"
        rec["error"] = err_msg
        rec["error_msg"] = err_msg
        rec["failed_at"] = failed_at
        return True, dict(rec)

    rec = update_ledger_atomic(state_path, _fail_tx)
    lock_removed = remove_lock_if_matches(locks_dir / f"review_{fp}.lock", expected_fp=fp)

    print(json.dumps({
        "ok": True,
        "action": "MARKED_FAILURE",
        "fp": fp,
        "error": rec["error"],
        "failed_at": rec["failed_at"],
        "lock_removed": lock_removed,
    }, ensure_ascii=False, indent=2))
    return 0


def handle_status(args: argparse.Namespace, state_path: Path, locks_dir: Path) -> int:
    state = load_state(state_path)
    triggered = state.get("triggered", {})
    filtered: dict[str, Any] = {}
    status_counts: dict[str, int] = {"pending": 0, "success": 0, "failure": 0, "voided": 0}

    for fp, rec in triggered.items():
        if not isinstance(rec, dict):
            continue
        if args.fp and fp != args.fp:
            continue
        rec_card = str(rec.get("card") or rec.get("card_id") or "")
        if args.card and rec_card.lower() != args.card.lower():
            continue
        filtered[fp] = rec
        eff_st = str(rec.get("status", "success"))
        status_counts[eff_st] = status_counts.get(eff_st, 0) + 1

    locks: list[dict[str, Any]] = []
    if locks_dir.is_dir():
        for lf in sorted(locks_dir.glob("review_*.lock")):
            try:
                meta = json.loads(lf.read_text(encoding="utf-8"))
            except Exception:
                meta = {"raw": lf.read_text(encoding="utf-8", errors="replace")}
            l_fp = meta.get("fp") if isinstance(meta, dict) else None
            l_card = str(meta.get("card") or "") if isinstance(meta, dict) else ""
            if args.fp and l_fp and l_fp != args.fp:
                continue
            if args.card and l_card and l_card.lower() != args.card.lower():
                continue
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
        "state_path": str(state_path),
        "locks_dir": str(locks_dir),
        "count": len(filtered),
        "status_counts": status_counts,
        "records": filtered,
        "active_locks": locks,
    }, ensure_ascii=False, indent=2))
    return 0


def _match_live_review_session(rec: dict[str, Any], sessions: list[Any]) -> tuple[str | None, list[str]]:
    """Return `(matched_session_key, ambiguous_session_keys)`.

    Uses strict raw string equality on structured `clientRef` (NEVER `.strip()`),
    exact `[review_ref:<client_ref>]` / token-bounded match in preview/title only when
    structured `clientRef` is absent/empty, canonical `workdir` check, and ambiguity
    detection when >1 distinct live sessions match.
    """
    client_ref = str(rec.get("client_ref") or "").strip()
    card_id = str(rec.get("card") or rec.get("card_id") or "").strip()
    rec_ws_raw = str(rec.get("workspace") or "").strip()
    ws_norm = os.path.normcase(os.path.normpath(rec_ws_raw)) if rec_ws_raw else ""
    rec_agent = str(rec.get("agent") or "").strip().lower()
    started_dt = parse_iso(rec.get("started_at")) or parse_iso(rec.get("ts"))

    def _workdir_and_agent_ok(sess: dict[str, Any]) -> bool:
        if ws_norm:
            s_ws_raw = str(sess.get("workdir") or "").strip()
            if not s_ws_raw:
                return False
            s_ws_norm = os.path.normcase(os.path.normpath(s_ws_raw))
            if s_ws_norm != ws_norm:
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
        # Priority 1: strict RAW equality on structured `clientRef` field (NO `.strip()`!)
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

        # Priority 2: exact `[review_ref:<client_ref>]` tag or strict token-boundary match in preview/title.
        # NEVER match any session that carries a non-empty structured `clientRef` (including whitespace-padded!).
        exact_tag = f"[review_ref:{client_ref}]"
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
                # Any non-empty structured clientRef that failed raw equality is a conflict -> skip
                continue
            for field in ("preview", "title"):
                val = sess.get(field)
                if not isinstance(val, str) or not val:
                    continue
                if exact_tag in val or bounded_re.search(val):
                    p2_matches.append(skey.strip())
                    break
        return _finalize(p2_matches)

    # Priority 3: fallback heuristic ONLY when a legacy pending record has no client_ref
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


def _load_state_strict_for_reconcile(state_path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        return load_state(state_path, strict=True), None
    except SystemExit as exc:
        return None, str(exc)


def handle_reconcile(args: argparse.Namespace, state_path: Path, locks_dir: Path) -> int:
    state_snap, load_err = _load_state_strict_for_reconcile(state_path)
    if state_snap is None:
        err_msg = load_err or f"复核账本损坏或不可读：{state_path}"
        print(json.dumps({
            "ok": False,
            "action": "RECONCILE_ABORTED_CORRUPT_LEDGER",
            "state_path": str(state_path),
            "error": err_msg,
        }, ensure_ascii=False, indent=2))
        print(err_msg, file=sys.stderr)
        return 1
    triggered_snap = state_snap["triggered"]
    now = utc_now()
    lease_sec = max(0, int(args.lease_sec))
    port = resolve_ops_port(args)

    results: list[dict[str, Any]] = []
    orphan_reclaimed: list[dict[str, Any]] = []
    orphan_skipped_active: list[dict[str, Any]] = []

    # Part 1: Reconcile pending review ledger records
    mirasim_cmd: list[str] | None = None
    for fp, rec in list(triggered_snap.items()):
        if not isinstance(rec, dict) or rec.get("status", "success") != "pending":
            continue
        if args.fp and fp != args.fp:
            continue

        lock_path = locks_dir / f"review_{fp}.lock"
        lock_pid = rec.get("pid")
        lmeta: dict[str, Any] = {}
        if lock_path.is_file():
            try:
                raw_m = json.loads(lock_path.read_text(encoding="utf-8"))
                if isinstance(raw_m, dict):
                    lmeta = raw_m
                    lock_pid = lmeta.get("pid", lock_pid)
            except Exception:
                pass

        started_candidates = [
            dt
            for dt in (
                parse_iso(rec.get("started_at")),
                parse_iso(rec.get("ts")),
                parse_iso(lmeta.get("started_at")),
            )
            if dt is not None
        ]
        started_dt = min(started_candidates) if started_candidates else None

        is_detached_hold = (
            bool(rec.get("detached_hold"))
            or rec.get("mode") == "mcp-lock"
            or rec.get("requested_mode") == "mcp-lock"
            or bool(lmeta.get("detached_hold"))
            or lmeta.get("mode") == "mcp-lock"
        )

        if is_detached_hold:
            ttl_candidates = [
                int(v)
                for v in (rec.get("hold_ttl_sec"), lmeta.get("hold_ttl_sec"))
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
            ]
            eff_hold_ttl = min(ttl_candidates) if ttl_candidates else DEFAULT_HOLD_TTL_SEC
            exp_candidates = [
                dt
                for dt in (
                    parse_iso(rec.get("hold_expires_at")),
                    parse_iso(lmeta.get("hold_expires_at")),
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
            age_sec = (now - started_dt).total_seconds() if started_dt else float(lease_sec + 1)
            expired = age_sec > lease_sec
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
            port,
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

        matched_key, ambiguous_keys = _match_live_review_session(rec, sess_data)
        if ambiguous_keys:
            results.append({
                "fp": fp,
                "outcome": "ambiguous_live_sessions",
                "matched_session_keys": ambiguous_keys,
                "reason": (
                    f"multiple distinct live sessions ({len(ambiguous_keys)}) matched client_ref; "
                    "kept pending & lock"
                ),
            })
            continue

        reconciled_at = utc_now_iso()
        if matched_key:
            def _apply_reconcile_ok(cur_state: dict[str, Any]) -> tuple[bool, bool]:
                cur = cur_state.setdefault("triggered", {}).get(fp)
                if not isinstance(cur, dict) or cur.get("status", "success") != "pending":
                    return False, False
                cur["status"] = "success"
                cur["delivery_mode"] = cur.get("delivery_mode") or cur.get("mode") or "mcp-lock"
                cur["sessionKey"] = matched_key
                cur["reconciled_at"] = reconciled_at
                cur["reconcile_outcome"] = "matched_live_session"
                cur["ts"] = reconciled_at
                return True, True

            applied = update_ledger_atomic(state_path, _apply_reconcile_ok)
            if applied:
                remove_lock_if_matches(lock_path, expected_fp=fp)
                results.append({
                    "fp": fp,
                    "outcome": "reconciled_success",
                    "sessionKey": matched_key,
                })
        else:
            def _apply_reconcile_fail(cur_state: dict[str, Any]) -> tuple[bool, bool]:
                cur = cur_state.setdefault("triggered", {}).get(fp)
                if not isinstance(cur, dict) or cur.get("status", "success") != "pending":
                    return False, False
                cur["status"] = "failure"
                cur["error_code"] = "reconciled_no_session"
                cur["error"] = "reconciled_no_session"
                cur["error_msg"] = "reconciled against live sessions: no matching session created"
                cur["reconciled_at"] = reconciled_at
                cur["reconcile_outcome"] = "no_live_session"
                return True, True

            applied = update_ledger_atomic(state_path, _apply_reconcile_fail)
            if applied:
                remove_lock_if_matches(lock_path, expected_fp=fp)
                results.append({
                    "fp": fp,
                    "outcome": "reconciled_failure",
                    "error_code": "reconciled_no_session",
                })

    # Part 2: Orphan-lock recovery for review_*.lock only (strict ledger reload -> fail-closed!)
    ledger_missing = not state_path.is_file()
    latest_state, latest_err = _load_state_strict_for_reconcile(state_path)
    if latest_state is None:
        err_msg = latest_err or f"复核账本损坏或不可读：{state_path}"
        print(json.dumps({
            "ok": False,
            "action": "RECONCILE_ABORTED_CORRUPT_LEDGER",
            "state_path": str(state_path),
            "error": err_msg,
        }, ensure_ascii=False, indent=2))
        print(err_msg, file=sys.stderr)
        return 1
    latest_triggered = latest_state["triggered"]
    ledger_missing_indeterminate = False

    if locks_dir.is_dir():
        for lf in sorted(locks_dir.glob("review_*.lock")):
            meta: dict[str, Any] = {}
            meta_parse_ok = False
            try:
                raw_meta = json.loads(lf.read_text(encoding="utf-8"))
                if isinstance(raw_meta, dict):
                    meta = raw_meta
                    meta_parse_ok = True
            except Exception:
                meta = {}

            file_fp = lf.stem[len("review_"):] if lf.stem.startswith("review_") else None
            raw_meta_fp = meta.get("fp")
            meta_errors: list[str] = []
            if meta_parse_ok:
                if "fp" in meta and (not isinstance(raw_meta_fp, str) or not raw_meta_fp.strip()):
                    meta_errors.append("invalid_fp_type")
                elif isinstance(raw_meta_fp, str) and file_fp and raw_meta_fp != file_fp:
                    meta_errors.append("fp_filename_mismatch")
                if "detached_hold" in meta and not isinstance(meta["detached_hold"], bool):
                    meta_errors.append("invalid_detached_hold_type")
                if "mode" in meta and meta["mode"] is not None and not isinstance(meta["mode"], str):
                    meta_errors.append("invalid_mode_type")
                if "hold_ttl_sec" in meta and meta["hold_ttl_sec"] is not None:
                    hv = meta["hold_ttl_sec"]
                    if isinstance(hv, bool) or not isinstance(hv, (int, float)) or hv < 0:
                        meta_errors.append("invalid_hold_ttl_sec")
                if "hold_expires_at" in meta and meta["hold_expires_at"] is not None:
                    ev = meta["hold_expires_at"]
                    if not isinstance(ev, str) or parse_iso(ev) is None:
                        meta_errors.append("invalid_hold_expires_at")
                if (
                    "started_at" not in meta
                    or not isinstance(meta["started_at"], str)
                    or parse_iso(meta["started_at"]) is None
                ):
                    meta_errors.append("invalid_started_at")
                if "pid" in meta and (
                    isinstance(meta["pid"], bool)
                    or not isinstance(meta["pid"], int)
                    or meta["pid"] <= 0
                ):
                    meta_errors.append("invalid_pid_type")

            l_fp = raw_meta_fp if (isinstance(raw_meta_fp, str) and raw_meta_fp.strip()) else file_fp
            if args.fp and l_fp and l_fp != args.fp and (not file_fp or file_fp != args.fp):
                continue

            rec = latest_triggered.get(l_fp) if l_fp else None
            if rec is None and file_fp and file_fp != l_fp:
                rec = latest_triggered.get(file_fp)
            if isinstance(rec, dict) and rec.get("status", "success") == "pending":
                continue

            l_pid = meta.get("pid")
            l_started = parse_iso(meta.get("started_at")) if isinstance(meta.get("started_at"), str) else None
            if l_started is None:
                try:
                    l_started = datetime.fromtimestamp(lf.stat().st_mtime, tz=timezone.utc)
                except OSError:
                    l_started = now
            age_sec = (now - l_started).total_seconds()
            alive = is_pid_alive(l_pid)
            is_terminal_rec = isinstance(rec, dict) and rec.get("status", "success") in ("success", "failure", "voided")

            # Fail-closed guard: unparseable or abnormal lock metadata without terminal ledger proof -> keep unless --force-reconcile
            if (not is_terminal_rec) and ((not meta_parse_ok) or bool(meta_errors)) and not args.force_reconcile:
                if ledger_missing:
                    ledger_missing_indeterminate = True
                kept_bad: dict[str, Any] = {
                    "file": lf.name,
                    "fp": l_fp,
                    "pid": l_pid,
                    "age_seconds": round(age_sec, 1),
                    "abnormal_lock_meta": True,
                    "reason": (
                        "INDETERMINATE_LEDGER_STATE"
                        if ledger_missing
                        else "abnormal_lock_meta_kept"
                    ),
                }
                if not meta_parse_ok:
                    kept_bad["corrupt_lock_meta"] = True
                if meta_errors:
                    kept_bad["meta_errors"] = meta_errors
                if ledger_missing:
                    kept_bad["ledger_missing_indeterminate"] = True
                orphan_skipped_active.append(kept_bad)
                continue

            # Fail-closed guard: active detached_hold lock within hold_ttl_sec MUST NEVER be deleted
            # as a dead_pid_orphan when no terminal ledger proof exists (including missing ledger!).
            l_detached = (meta.get("detached_hold") is True) or (meta.get("mode") == "mcp-lock")
            if l_detached and not is_terminal_rec:
                raw_ttl = meta.get("hold_ttl_sec")
                eff_hold_ttl = (
                    int(raw_ttl)
                    if isinstance(raw_ttl, (int, float)) and not isinstance(raw_ttl, bool) and raw_ttl >= 0
                    else DEFAULT_HOLD_TTL_SEC
                )
                hold_exp_dt = parse_iso(meta.get("hold_expires_at"))
                hold_expired = (age_sec > eff_hold_ttl) or (hold_exp_dt is not None and now > hold_exp_dt)
                if not hold_expired and not args.force_reconcile:
                    kept_item: dict[str, Any] = {
                        "file": lf.name,
                        "fp": l_fp,
                        "pid": l_pid,
                        "detached_hold": True,
                        "hold_ttl_sec": eff_hold_ttl,
                        "age_seconds": round(age_sec, 1),
                        "reason": (
                            "INDETERMINATE_LEDGER_STATE"
                            if ledger_missing
                            else "detached_hold_active_kept"
                        ),
                    }
                    if ledger_missing:
                        ledger_missing_indeterminate = True
                        kept_item["ledger_missing_indeterminate"] = True
                    orphan_skipped_active.append(kept_item)
                    continue

                # Detached hold has expired (or --force-reconcile): reclaim only when expired or forced
                try:
                    lf.unlink()
                    orphan_reclaimed.append({
                        "file": lf.name,
                        "fp": l_fp,
                        "pid": l_pid,
                        "pid_alive": alive,
                        "detached_hold": True,
                        "age_seconds": round(age_sec, 1),
                        "reason": (
                            "detached_hold_expired_orphan"
                            if hold_expired
                            else "force_reconcile_detached_orphan"
                        ),
                    })
                except OSError:
                    pass
                continue

            if is_terminal_rec or (not alive) or (age_sec > lease_sec) or args.force_reconcile:
                try:
                    lf.unlink()
                    orphan_reclaimed.append({
                        "file": lf.name,
                        "fp": l_fp,
                        "pid": l_pid,
                        "pid_alive": alive,
                        "age_seconds": round(age_sec, 1),
                        "reason": (
                            f"terminal_ledger({rec.get('status', 'success')})"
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

    reconcile_out: dict[str, Any] = {
        "ok": True,
        "action": "RECONCILED",
        "pending_results": results,
        "reclaimed_orphan_locks": orphan_reclaimed,
        "active_locks_kept": orphan_skipped_active,
    }
    if ledger_missing_indeterminate:
        reconcile_out["ledger_missing_indeterminate"] = True
    print(json.dumps(reconcile_out, ensure_ascii=False, indent=2))
    return 0


def handle_void(args: argparse.Namespace, state_path: Path, locks_dir: Path) -> int:
    fp = args.void.strip()
    reason = (args.reason or "").strip()
    if not reason:
        raise SystemExit("[ERROR] --void 必须提供非空 --reason 说明作废原因。")

    def _void_tx(cur_state: dict[str, Any]) -> tuple[bool, tuple[bool, dict[str, Any]]]:
        triggered = cur_state.setdefault("triggered", {})
        rec = triggered.get(fp)
        if not isinstance(rec, dict):
            raise SystemExit(f"[ERROR] 复核账本中未找到 fp={fp}。")
        if rec.get("status") == "voided":
            return False, (True, dict(rec))

        history = list(rec.get("history", []))
        prev_snap = {k: v for k, v in rec.items() if k != "history"}
        if "status" not in prev_snap:
            prev_snap["status"] = "success"
        history.append(prev_snap)

        rec["history"] = history
        rec["status"] = "voided"
        rec["voided_at"] = utc_now_iso()
        rec["void_reason"] = reason
        return True, (False, dict(rec))

    already_voided, rec = update_ledger_atomic(state_path, _void_tx)

    removed_locks: list[str] = []
    lock_path = locks_dir / f"review_{fp}.lock"
    if remove_lock_if_matches(lock_path, expected_fp=fp):
        removed_locks.append(lock_path.name)

    if already_voided:
        print(json.dumps({
            "ok": True,
            "action": "ALREADY_VOIDED",
            "fp": fp,
            "lock_removed": bool(removed_locks),
            "removed_locks": removed_locks,
            "record": rec,
        }, ensure_ascii=False, indent=2))
        return 0

    print(json.dumps({
        "ok": True,
        "action": "VOIDED",
        "fp": fp,
        "void_reason": reason,
        "lock_removed": bool(removed_locks),
        "removed_locks": removed_locks,
    }, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=(
            "Trigger cross-family Mirasim review assistant "
            "(tri-track: chat thread primary + prompt fallback + mcp-lock controller handoff)."
        )
    )
    ap.add_argument("--workspace", default=None, help="Target workspace root directory.")
    ap.add_argument("--card", default=None, help="Task card ID, e.g. T3, T27.")
    ap.add_argument("--reviewer", default=None, help="Override reviewer id/name/alias from config.")
    ap.add_argument("--room", default=None, help="Mirasim chat room for Mode A (default from config or 'general').")
    ap.add_argument("--port", type=int, default=None, help="Mirasim local server port (default from config or 4970).")
    ap.add_argument(
        "--mode",
        choices=("auto", "chat", "prompt", "mcp-lock"),
        default="auto",
        help=(
            "Delivery track: auto (chat primary, fallback to prompt on chatOpen unavailable), "
            "chat, prompt, or mcp-lock (lock + pending + return MCP prompt payload)."
        ),
    )
    ap.add_argument("--timeout", type=int, default=15000, help="Handshake timeout in ms for Mode B prompt (default: 15000).")
    ap.add_argument(
        "--quiet",
        choices=("default", "true", "false"),
        default="default",
        help="Optional --quiet override for Mode B prompt or Mode C mcp-lock.",
    )
    ap.add_argument("--flat", action="store_true", help="Mode A: post in room main flow instead of an isolated thread.")
    ap.add_argument("--skip-check", action="store_true", help="Skip running workspace/parent check_handoff.py.")
    ap.add_argument("--force", action="store_true", help="Ignore deduplication ledger and re-trigger.")
    ap.add_argument("--dry-run", action="store_true", help="Validate all gates and print payload without dispatching.")
    ap.add_argument(
        "--hold-ttl",
        type=int,
        default=DEFAULT_HOLD_TTL_SEC,
        help="Detached hold grace TTL in seconds for --mode mcp-lock before --reconcile may reclaim (default: 600).",
    )
    ap.add_argument(
        "--lease-sec",
        "--lock-ttl",
        dest="lease_sec",
        type=int,
        default=DEFAULT_LEASE_SEC,
        help="Non-detached pending/orphan lock lease TTL in seconds for --reconcile (default: 120).",
    )

    # Operational & recovery actions
    ap.add_argument("--commit", action="store_true", help="Finalize mcp-lock pending review record to success.")
    ap.add_argument("--fail", action="store_true", help="Finalize mcp-lock pending review record to failure.")
    ap.add_argument("--fp", default=None, help="Review fingerprint (used by --commit/--fail/--status/--reconcile).")
    ap.add_argument("--session-key", default=None, help="SessionKey returned by MCP prompt (for --commit).")
    ap.add_argument("--error", default=None, help="Failure reason (for --fail).")
    ap.add_argument("--status", action="store_true", help="Show review ledger records and active review locks.")
    ap.add_argument("--reconcile", action="store_true", help="Reconcile pending review records and reclaim orphan locks.")
    ap.add_argument("--force-reconcile", action="store_true", help="Force reconcile even if detached_hold/PID appears active.")
    ap.add_argument("--void", default=None, metavar="FP", help="Manually void a review ledger record (requires --reason).")
    ap.add_argument("--reason", default=None, help="Reason for --void.")

    # Config & isolation overrides
    ap.add_argument("--config", default=None, help="Path to external review-assistants.json.")
    ap.add_argument("--state-path", default=None, help="Path to idempotency state ledger JSON.")
    ap.add_argument(
        "--locks-dir",
        "--lock-dir",
        dest="locks_dir",
        default=None,
        help="Directory for atomic O_EXCL lock files.",
    )
    ap.add_argument("--mirasim-cmd", default=None, help="Override Mirasim CLI executable (for custom install or tests).")
    args = ap.parse_args(argv)

    state_path = Path(args.state_path).expanduser() if args.state_path else DEFAULT_STATE_PATH
    if args.locks_dir:
        locks_dir = Path(args.locks_dir).expanduser()
    elif args.state_path:
        locks_dir = state_path.parent / "locks"
    else:
        locks_dir = Path.home() / ".mirasim" / "locks"

    ops_actions = [
        bool(args.commit),
        bool(args.fail),
        bool(args.status),
        bool(args.reconcile),
        bool(args.void),
    ]
    if sum(ops_actions) > 1 or (args.dry_run and sum(ops_actions) >= 1):
        raise SystemExit(
            "[ERROR] 操作模式互斥：--dry-run / --commit / --fail / --status / --reconcile / --void 不可混用。"
        )

    if args.status:
        return handle_status(args, state_path, locks_dir)
    if args.reconcile:
        return handle_reconcile(args, state_path, locks_dir)
    if args.void:
        return handle_void(args, state_path, locks_dir)
    if args.commit:
        return handle_commit(args, state_path, locks_dir)
    if args.fail:
        return handle_fail(args, state_path, locks_dir)

    if not args.workspace or not args.card:
        raise SystemExit("[ERROR] 触发复核需要 --workspace 与 --card 参数。")

    cfg = load_config(args.config)
    port = args.port if args.port is not None else cfg["default_port"]
    room = args.room if args.room is not None else cfg["default_room"]

    ws = Path(args.workspace).resolve()
    if not ws.is_dir():
        raise SystemExit(f"[ERROR] 工作区目录不存在：{ws}")

    card_path = find_card(ws, args.card)
    text = card_path.read_text(encoding="utf-8", errors="replace")

    # Gate 1: strictly parse `## 进度回写` (skipping fenced code blocks); status must strictly be 🟡待复核
    status, exec_line = extract_progress_section_fields(text)
    if not is_pending_review_status(status):
        raise SystemExit(f"[BLOCKED] 任务卡「## 进度回写」当前状态为 {status!r}，不是「🟡待复核」，拒绝触发复核。")

    # Gate 2: multi-family extraction + snapshot superset + UNKNOWN hard block
    declared_exec_fams = detect_families(exec_line, cfg["custom_families"])
    if not declared_exec_fams or "UNKNOWN" in declared_exec_fams:
        raise SystemExit(
            f"[BLOCKED] 执行方模型家族缺失或含 UNKNOWN（解析结果={sorted(declared_exec_fams)}），"
            "默认路径硬阻断，请先在卡面执行方行补齐规范家族名。"
        )

    evidence_fams, snapshot_info = verify_snapshot_evidence(
        ws, card_path, exec_line, declared_exec_fams, cfg["custom_families"]
    )
    effective_exec_fams = declared_exec_fams | evidence_fams
    if not effective_exec_fams or "UNKNOWN" in effective_exec_fams:
        raise SystemExit(
            f"[BLOCKED] 有效执行方家族集合非法（{sorted(effective_exec_fams)}），硬阻断触发。"
        )
    exec_fams_label = "+".join(sorted(effective_exec_fams))

    visible_text = strip_fenced_and_html_comments(text)
    m_prod = re.search(r"^>[ \t]*产物类型[：:][ \t]*([^\r\n]+)", visible_text, flags=re.MULTILINE)
    product_type = m_prod.group(1).strip() if m_prod else ""

    m_override = re.search(r"^>[ \t]*指定复核助手[：:][ \t]*([^\r\n]+)", visible_text, flags=re.MULTILINE)
    card_override = m_override.group(1).strip() if m_override else None

    # Gate 3: review prompt must exist
    review_prompt = extract_review_prompt(text)
    if not review_prompt:
        raise SystemExit(f"[BLOCKED] 任务卡 {card_path.name} 未包含「## 📋 独立复核...提示词」段落，不自动触发。")

    # Gate 4: reviewer selection & set-based family mutual exclusion
    chosen, reason = choose_reviewer(
        args.reviewer, card_override, product_type, effective_exec_fams, cfg
    )

    # Gate 5: workspace or parent check_handoff.py --role executor --card <CARD>
    check_script, check_source = resolve_check_handoff(ws)
    check_status = "skipped"
    if check_script is not None and not args.skip_check:
        rc_proc = subprocess.run(
            [sys.executable, str(check_script), "--role", "executor", "--card", args.card],
            cwd=str(ws),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if rc_proc.returncode != 0:
            if rc_proc.stdout:
                print(rc_proc.stdout)
            if rc_proc.stderr:
                print(rc_proc.stderr, file=sys.stderr)
            raise SystemExit(
                f"[BLOCKED] check_handoff.py（{check_source}: {check_script}）"
                f"--role executor --card {args.card} 未通过（exit={rc_proc.returncode}），拒绝触发复核。"
            )
        check_status = "PASS"
    elif check_script is None and not args.skip_check:
        check_status = "not_found"

    # Gate 6: idempotency ledger check (`pending` is UNCONDITIONALLY blocked even with --force!)
    fp = hashlib.sha256(f"{card_path}|{exec_line}|{chosen['id']}".encode("utf-8")).hexdigest()[:16]
    state = load_state(state_path, strict=True)
    prev = state.get("triggered", {}).get(fp)
    if isinstance(prev, dict):
        prev_status = prev.get("status", "success")
        if prev_status == "pending":
            print(json.dumps({
                "ok": False,
                "action": "ALREADY_PENDING",
                "fp": fp,
                "fingerprint": fp,
                "previous": prev,
            }, ensure_ascii=False, indent=2))
            return 1
        if prev_status == "success" and not args.force:
            print(json.dumps({
                "ok": True,
                "action": "ALREADY_TRIGGERED",
                "fp": fp,
                "fingerprint": fp,
                "previous": prev,
            }, ensure_ascii=False, indent=2))
            return 0

    rel_card = card_path.relative_to(ws).as_posix()
    use_thread = not args.flat
    is_mcp_lock = args.mode == "mcp-lock"
    hold_ttl_sec = max(0, int(args.hold_ttl))
    client_ref = f"review-{args.card}-{fp[:8]}-{secrets.token_hex(4)}"

    root_message = (
        f"【跨家族独立复核】{ws.name} / {args.card}（{card_path.stem}）\n"
        f"工作区：{ws}\n"
        f"执行方家族：{exec_fams_label} → 复核方：{chosen['name']}（{chosen['family']}）｜详情见回复线程"
    )
    chat_message = (
        f"@{chosen['name']} 自动触发跨家族独立复核（工作区：{ws}；任务卡：{rel_card}；"
        f"执行方家族：{exec_fams_label} → 复核方：{chosen['name']}/{chosen['family']}）。\n\n"
        f"请严格按以下卡面「独立复核提示词」与目标工作区 AGENTS.md / 协作规矩执行：\n\n"
        f"{review_prompt}"
    )
    prompt_message = build_prompt_mode_text(
        ws, card_path, rel_card, args.card, exec_fams_label, chosen, review_prompt
    )

    mcp_args: dict[str, Any] | None = None
    mcp_target_meta: dict[str, Any] = {}
    if is_mcp_lock:
        mcp_prompt_text = build_mcp_review_prompt(
            ws, card_path, rel_card, args.card, exec_fams_label, chosen, review_prompt, client_ref
        )
        mcp_args, mcp_target_meta = build_mcp_prompt_args(
            ws, chosen, client_ref, mcp_prompt_text, args.quiet
        )

    summary: dict[str, Any] = {
        "ok": True,
        "mode": "dry-run" if args.dry_run else ("mcp-lock" if is_mcp_lock else "dispatch"),
        "requested_delivery_mode": args.mode,
        "thread_isolated": use_thread,
        "workspace": str(ws),
        "card": str(card_path),
        "status": status,
        "executor_family": exec_fams_label,
        "declared_exec_families": sorted(declared_exec_fams),
        "evidence_families": sorted(evidence_fams),
        "effective_exec_families": sorted(effective_exec_fams),
        "snapshot": snapshot_info,
        "reviewer": chosen,
        "selection_reason": reason,
        "check_handoff": check_status,
        "check_handoff_source": check_source,
        "check_handoff_script": str(check_script) if check_script else None,
        "fp": fp,
        "fingerprint": fp,
        "room": room,
        "config_path": cfg["config_path"],
    }

    if args.dry_run:
        if args.mode in ("auto", "chat"):
            if use_thread:
                summary["root_message_preview"] = root_message
            summary["message_preview"] = chat_message
        if args.mode in ("auto", "prompt"):
            summary["prompt_fallback_preview"] = prompt_message
            summary["prompt_fallback_target"] = chosen.get("prompt_fallback") or {}
        if is_mcp_lock and mcp_args is not None:
            summary["detached_hold"] = True
            summary["hold_ttl_sec"] = hold_ttl_sec
            summary["client_ref_preview"] = client_ref
            summary["prompt_fallback_target"] = mcp_target_meta
            summary["mcp_payload_preview"] = {
                "action": "call",
                "atom": "prompt",
                "args": mcp_args,
            }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    mirasim_cmd = None if is_mcp_lock else resolve_mirasim_cmd(args.mirasim_cmd)
    lock_path = locks_dir / f"review_{fp}.lock"
    pid = os.getpid()
    started_dt = utc_now()
    started_at = started_dt.isoformat()
    hold_expires_at = (
        (started_dt + timedelta(seconds=hold_ttl_sec)).isoformat() if is_mcp_lock else None
    )

    lock_payload: dict[str, Any] = {
        "kind": "review",
        "fp": fp,
        "pid": pid,
        "workspace": str(ws),
        "card": args.card,
        "card_path": str(card_path),
        "reviewer": chosen["id"],
        "reviewer_id": chosen["id"],
        "reviewer_family": chosen["family"],
        "mode": args.mode,
        "detached_hold": is_mcp_lock,
        "client_ref": client_ref,
        "started_at": started_at,
    }
    if is_mcp_lock:
        lock_payload["hold_ttl_sec"] = hold_ttl_sec
        lock_payload["hold_expires_at"] = hold_expires_at

    acquire_excl_lock(lock_path, lock_payload)

    keep_lock_for_mcp = False
    try:
        pending_record: dict[str, Any] = {
            "ts": started_at,
            "started_at": started_at,
            "status": "pending",
            "workspace": str(ws),
            "card": args.card,
            "card_path": str(card_path),
            "reviewer": chosen["id"],
            "reviewer_id": chosen["id"],
            "reviewer_name": chosen["name"],
            "reviewer_family": chosen["family"],
            "executor_families": sorted(effective_exec_fams),
            "requested_mode": args.mode,
            "mode": args.mode,
            "detached_hold": is_mcp_lock,
            "client_ref": client_ref,
            "pid": pid,
            "sessionKey": None,
        }
        if is_mcp_lock:
            pending_record["hold_ttl_sec"] = hold_ttl_sec
            pending_record["hold_expires_at"] = hold_expires_at
            pending_record["agent"] = mcp_target_meta.get("agent")
            pending_record["model"] = mcp_target_meta.get("model")
            pending_record["effort"] = mcp_target_meta.get("effort")
            pending_record["route"] = mcp_target_meta.get("route")
            pending_record["assistant"] = mcp_target_meta.get("assistant")

        def _claim_pending(cur_state: dict[str, Any]) -> tuple[bool, tuple[str | None, dict[str, Any] | None]]:
            triggered = cur_state.setdefault("triggered", {})
            prev_rec = triggered.get(fp)
            if isinstance(prev_rec, dict):
                prev_st = prev_rec.get("status", "success")
                # `pending` is unconditionally blocked even with --force (must resolve via --commit/--fail/--reconcile/--void)
                if prev_st == "pending":
                    return False, ("ALREADY_PENDING", prev_rec)
                if prev_st == "success" and not args.force:
                    return False, ("ALREADY_TRIGGERED", prev_rec)

            history = list(prev_rec.get("history", [])) if isinstance(prev_rec, dict) else []
            if isinstance(prev_rec, dict):
                snap = {k: v for k, v in prev_rec.items() if k != "history"}
                if "status" not in snap:
                    snap["status"] = "success"
                history.append(snap)

            rec_copy = dict(pending_record)
            if history:
                rec_copy["history"] = history
            triggered[fp] = rec_copy
            return True, (None, None)

        early_action, existing_prev = update_ledger_atomic(state_path, _claim_pending)
        if early_action == "ALREADY_PENDING":
            print(json.dumps({
                "ok": False,
                "action": "ALREADY_PENDING",
                "fp": fp,
                "fingerprint": fp,
                "previous": existing_prev,
            }, ensure_ascii=False, indent=2))
            return 1
        if early_action == "ALREADY_TRIGGERED":
            print(json.dumps({
                "ok": True,
                "action": "ALREADY_TRIGGERED",
                "fp": fp,
                "fingerprint": fp,
                "previous": existing_prev,
            }, ensure_ascii=False, indent=2))
            return 0

        if is_mcp_lock and mcp_args is not None:
            keep_lock_for_mcp = True
            mcp_out = dict(summary)
            mcp_out.update({
                "ok": True,
                "action": "LOCKED_FOR_MCP",
                "delivery_mode": "mcp-lock",
                "fp": fp,
                "fingerprint": fp,
                "client_ref": client_ref,
                "lock_file": str(lock_path),
                "detached_hold": True,
                "hold_ttl_sec": hold_ttl_sec,
                "hold_expires_at": hold_expires_at,
                "mcp_payload": {
                    "action": "call",
                    "atom": "prompt",
                    "args": mcp_args,
                },
                "commit_hint": f"trigger_review.py --commit --fp {fp} --session-key <KEY>",
                "fail_hint": f"trigger_review.py --fail --fp {fp} --error \"<REASON>\"",
            })
            print(json.dumps(mcp_out, ensure_ascii=False, indent=2))
            return 0

        def _persist_failure(delivery_mode: str, err_detail: Any, fb_from: str | None = None) -> None:
            fail_ts = utc_now_iso()

            def _apply_fail(cur_state: dict[str, Any]) -> tuple[bool, None]:
                entry = cur_state.setdefault("triggered", {}).get(fp)
                if not isinstance(entry, dict):
                    entry = dict(pending_record)
                    cur_state["triggered"][fp] = entry
                entry.update({
                    "status": "failure",
                    "delivery_mode": delivery_mode,
                    "error": err_detail,
                    "failed_at": fail_ts,
                })
                if fb_from:
                    entry["fallback_from"] = fb_from
                return True, None

            update_ledger_atomic(state_path, _apply_fail)

        assert mirasim_cmd is not None
        actual_mode = args.mode
        fallback_from = None
        delivery_info: dict[str, Any] = {}

        if args.mode in ("auto", "chat"):
            ok, chat_res = dispatch_via_chat(
                mirasim_cmd, port, room, use_thread, root_message, chat_message, chosen
            )
            if ok:
                actual_mode = "chat"
                delivery_info = chat_res
            elif args.mode == "auto" and chat_res.get("unavailable"):
                fallback_from = "chat"
                ok2, prompt_res = dispatch_via_prompt(
                    mirasim_cmd, port, ws, args.timeout, args.quiet, prompt_message, chosen
                )
                if not ok2:
                    _persist_failure("prompt", prompt_res, fb_from=fallback_from)
                    raise SystemExit(
                        f"[ERROR] chatOpen refused: unavailable 后降级模式 B（prompt）仍失败：{prompt_res}"
                    )
                actual_mode = "prompt"
                delivery_info = prompt_res
            else:
                _persist_failure("chat", chat_res)
                raise SystemExit(f"[ERROR] Mode A chat post 失败：{chat_res}")
        else:
            ok2, prompt_res = dispatch_via_prompt(
                mirasim_cmd, port, ws, args.timeout, args.quiet, prompt_message, chosen
            )
            if not ok2:
                _persist_failure("prompt", prompt_res)
                raise SystemExit(f"[ERROR] Mode B prompt 复核触发失败：{prompt_res}")
            actual_mode = "prompt"
            delivery_info = prompt_res

        record: dict[str, Any] = {
            "ts": utc_now_iso(),
            "status": "success",
            "workspace": str(ws),
            "card": args.card,
            "card_path": str(card_path),
            "reviewer": chosen["id"],
            "reviewer_id": chosen["id"],
            "reviewer_family": chosen["family"],
            "executor_families": sorted(effective_exec_fams),
            "delivery_mode": actual_mode,
        }
        if fallback_from:
            record["fallback_from"] = fallback_from
        if actual_mode == "chat":
            record["room"] = room
            record["thread"] = delivery_info.get("thread")
            record["root_address"] = (delivery_info.get("root_post_result") or {}).get("address")
            record["address"] = (delivery_info.get("post_result") or {}).get("address")
        else:
            record["sessionKey"] = delivery_info.get("sessionKey")
            record["fallback_target"] = delivery_info.get("fallback_target")

        def _commit_success(cur_state: dict[str, Any]) -> tuple[bool, None]:
            triggered = cur_state.setdefault("triggered", {})
            existing = triggered.get(fp)
            if isinstance(existing, dict) and existing.get("history"):
                record["history"] = existing["history"]
            triggered[fp] = record
            return True, None

        update_ledger_atomic(state_path, _commit_success)

        summary["delivery_mode"] = actual_mode
        if fallback_from:
            summary["fallback_from"] = fallback_from
        summary.update(delivery_info)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        if not keep_lock_for_mcp:
            release_lock_safely(lock_path, pid, expected_fp=fp)


if __name__ == "__main__":
    raise SystemExit(main())
