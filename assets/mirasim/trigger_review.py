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
import shlex
import shutil
import subprocess
import sys
import time
import unicodedata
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

FAMILY_ALIAS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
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

# Backward-compatible tuple view of built-in family keywords
FAMILY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Cognition", ("cognition", "swe-2", "swe2", "devin")),
    ("DeepSeek", ("deepseek", "深度求索")),
    ("Google", ("google", "deepmind", "gemini", "gemma", "palm")),
    ("OpenAI", ("openai", "chatgpt", "codex", "gpt-", "gpt4", "gpt5", "gpt6", "o1-", "o3-", "o4-")),
    ("Anthropic", ("anthropic", "claude", "opus", "sonnet", "haiku")),
    ("GLM", ("glm", "zhipu", "智谱", "chatglm", "bigmodel")),
    ("Moonshot", ("kimi", "moonshot", "月之暗面")),
    ("Alibaba", ("qwen", "通义", "千问", "阿里", "alibaba", "aliyun", "dashscope")),
    ("xAI", ("grok", "xai", "x.ai")),
    ("MiniMax", ("minimax", "稀宇", "海螺", "hailuo", "abab")),
    ("Xiaomi", ("mimo", "xiaomi", "小米")),
    ("Mistral", ("mistral", "mixtral", "codestral", "pixtral", "ministral")),
    ("Meta", ("llama", "meta-llama", "meta")),
    ("Cohere", ("cohere", "command-r")),
)

UNKNOWN_TOKENS: frozenset[str] = frozenset({
    "unknown",
    "unk",
    "未知",
    "不明",
    "待填",
    "未填",
    "tbd",
    "todo",
    "none",
    "null",
    "n/a",
    "na",
    "?",
    "空",
    "无",
    "略",
    "-",
    "—",
    "--",
})

_FAMILY_STRIP_CHARS = " \t\u3000—–-:：;；,，。/|.·()（）[]【】<>`'\""
_FAMILY_FORBIDDEN_CHARS_RE = re.compile(r"[+＋、,，/;；&|｜()（）\[\]【】<>`'\"\r\n]")
_V1_PAREN_FAMILY_RE = re.compile(r"^([^()]+?)[ \t]*\(([^()]+)\)$")
_FAMILY_PLACEHOLDER_RE = re.compile(
    r"【待填|【TODO|TODO】|\[TODO\b|<TODO\b|YYYY-MM-DD|<fill|\[fill|<待填|\[待填",
    re.I,
)

_META_FIELD_KEYWORDS = (
    r"工具|模型|家族|模型家族|开工|交回|日期|时间|产物|结论|报告|结果|一句话结果|"
    r"Swarm\s*快照|成员快照|子代理快照|模型快照|swarm_snapshot|member_snapshot|snapshot|"
    r"偏离|状态|说明|备注|来源|date|started|finished|status|model|tool|report|artifact"
)
_UNBRACKETED_FAMILY_STOP_RE = re.compile(
    r"[｜|；;\r\n）\)]"
    r"|(?:[ \t]*[/,，、][ \t]*(?:"
    rf"(?:{_META_FIELD_KEYWORDS})(?=[：:\s]|$)"
    r"|[\u4e00-\u9fffA-Za-z_]+[ \t]*[：:]"
    r"|20\d{2}[-/.年]\d{1,2}"
    r"))"
    rf"|(?:[ \t]+(?:{_META_FIELD_KEYWORDS})(?=[：:\s]))",
    re.IGNORECASE,
)

_REVIEWER_PREFIX_RE_SRC = (
    r"(?:(?:[一二三四五六七八九十\d]{1,2}审|初审|复审|终审|盲审|跨家族|[Rr]\d{1,2})"
    r"(?:[ \t]*[-－][ \t]*|[ \t]+)?)"
)
_REVIEWER_PROGRESS_LINE_RE = re.compile(
    rf"^(?:[-*+][ \t]+)?\*{{0,2}}{_REVIEWER_PREFIX_RE_SRC}?\*{{0,2}}复核方\*{{0,2}}"
    r"(?:[ \t]*(?:（[^（）\n]{1,24}）|\([^()\n]{1,24}\)|【[^【】\n]{1,24}】|\[[^\[\]\n]{1,24}\]|[RrvV]?\d{1,2}))?"
    r"\*{0,2}[ \t]*[：:][ \t]*(.*)$"
)


def display_path(p: str | Path, *, expand_unc: bool = False) -> Path:
    """Return external display Path preserving Windows mapped drive letters unless expand_unc=True."""
    expanded = os.path.expanduser(str(p))
    if expand_unc:
        try:
            return Path(expanded).resolve()
        except OSError:
            return Path(os.path.abspath(expanded))
    return Path(os.path.abspath(expanded))


def canonical_path(p: str | Path) -> str:
    """Return canonical resolved path string (with abspath fallback) for internal fingerprinting & matching."""
    expanded = os.path.expanduser(str(p))
    try:
        return str(Path(expanded).resolve())
    except OSError:
        return os.path.abspath(expanded)


def norm_canonical_path(p: str | Path) -> str:
    """Return normcase(normpath(canonical_path(p))) for cross-platform path equality."""
    raw = str(p).strip()
    if not raw:
        return ""
    return os.path.normcase(os.path.normpath(canonical_path(raw)))


def _has_unicode_cf(raw: str) -> bool:
    """Return True if raw (or its NFKC form) contains any Unicode Cf format-control char (e.g. ZWSP, SHY, BOM)."""
    if any(unicodedata.category(ch) == "Cf" for ch in raw):
        return True
    nfkc = unicodedata.normalize("NFKC", raw)
    return any(unicodedata.category(ch) == "Cf" for ch in nfkc)


def _strip_unicode_cf(raw: str) -> str:
    """Remove all Unicode Cf format-control characters."""
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Cf")


def _nfkc_strip(raw: str) -> str:
    """Normalize compatibility/fullwidth homoglyphs via NFKC, strip Cf format controls, and trim whitespace."""
    return _strip_unicode_cf(unicodedata.normalize("NFKC", raw)).strip()


def _is_reserved_unknown(raw: str) -> bool:
    norm = _nfkc_strip(raw)
    if not norm:
        return True
    if norm.casefold() in UNKNOWN_TOKENS:
        return True
    if _FAMILY_PLACEHOLDER_RE.search(norm):
        return True
    return False


_ALIAS_WRAPPER_CHARS = "`\"'“”()（）[]【】 \t\r\n"


def _unwrap_alias_token(tok: str) -> str:
    """Iteratively strip outer wrapper punctuation, whitespace, and leading `@` until stable."""
    cur = tok
    while True:
        nxt = cur.strip(_ALIAS_WRAPPER_CHARS).lstrip("@").strip(_ALIAS_WRAPPER_CHARS)
        if nxt == cur:
            return cur
        cur = nxt


def _validate_clean_str_field(
    raw: Any,
    field_label: str,
    *,
    required: bool = False,
    forbid_unknown: bool = False,
    forbid_internal_whitespace: bool = False,
) -> str | None:
    """Validate a config/delivery string field fail-closed.

    1. Reject non-str values (when not None).
    2. Reject Unicode Cf characters in the RAW string BEFORE normalization.
    3. Reject whitespace-only strings (even on optional fields).
    4. Normalize via NFKC + strip and optionally reject internal whitespace.
    5. Optionally reject empty-after-unwrap and UNKNOWN/placeholder tokens (raw or unwrapped).
    """
    if raw is None:
        if required:
            raise SystemExit(f"[BLOCKED] {field_label} 缺失（不能为空）。")
        return None
    if not isinstance(raw, str):
        raise SystemExit(
            f"[BLOCKED] {field_label} 须为字符串（实际类型：{type(raw).__name__}）。"
        )
    if _has_unicode_cf(raw):
        raise SystemExit(
            f"[BLOCKED] {field_label} 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{raw!r}"
        )
    if raw == "":
        if required:
            raise SystemExit(f"[BLOCKED] {field_label} 不能为空字符串。")
        return None
    norm = _nfkc_strip(raw)
    if not norm:
        raise SystemExit(f"[BLOCKED] {field_label} 不能为空白字符串：{raw!r}")
    if forbid_internal_whitespace and (re.search(r"\s", raw.strip()) or re.search(r"\s", norm)):
        raise SystemExit(f"[BLOCKED] {field_label} 不能包含内部空白字符：{raw!r}")
    if forbid_unknown:
        unwrapped = _unwrap_alias_token(norm)
        if not unwrapped or _is_reserved_unknown(norm) or _is_reserved_unknown(unwrapped):
            raise SystemExit(f"[BLOCKED] {field_label} 禁止使用空、纯包装或 UNKNOWN 保留词：{raw!r}")
    return norm


def _match_all_builtin_families(token: str) -> set[str]:
    """Non-short-circuit match of a token against all 14 canonical built-in families."""
    norm = _nfkc_strip(token)
    if not norm:
        return set()
    found: set[str] = set()
    canon = _BUILTIN_FAMILY_CASEFOLD.get(norm.casefold())
    if canon is not None:
        found.add(canon)
    for fam, pat in FAMILY_ALIAS_PATTERNS:
        if pat.search(norm):
            found.add(fam)
    return found


def _match_builtin_family(token: str) -> tuple[str | None, bool]:
    """Match a token against the 14 canonical built-in families. Returns (canon, is_exact)."""
    norm = _nfkc_strip(token)
    if not norm:
        return None, False
    canon = _BUILTIN_FAMILY_CASEFOLD.get(norm.casefold())
    if canon is not None:
        return canon, True
    for fam, pat in FAMILY_ALIAS_PATTERNS:
        if pat.fullmatch(norm):
            return fam, True
    matched = _match_all_builtin_families(norm)
    if len(matched) == 1:
        return next(iter(matched)), False
    return None, False


def _custom_token_pattern(tok: str) -> str:
    esc = re.escape(tok)
    ch0, ch1 = tok[0], tok[-1]
    left = r"(?<![A-Za-z0-9_])" if (ch0.isascii() and (ch0.isalnum() or ch0 == "_")) else ""
    right = r"(?![A-Za-z0-9_])" if (ch1.isascii() and (ch1.isalnum() or ch1 == "_")) else ""
    return f"{left}{esc}{right}"


def _validate_custom_family_key(
    raw: Any,
    *,
    allow_builtin_extend: bool = False,
) -> tuple[str | None, str]:
    if not isinstance(raw, str):
        return None, "家族名须为字符串"
    if _has_unicode_cf(raw):
        return None, f"家族名 {raw!r} 禁止包含零宽/不可见格式控制字符（Unicode Cf）"
    s = _nfkc_strip(raw)
    if not s:
        return None, "家族名不能为空"
    if _FAMILY_PLACEHOLDER_RE.search(s):
        return None, "家族名不能为占位符"
    if s.casefold() in UNKNOWN_TOKENS:
        return None, f"禁止使用空/未知保留词 {s!r}"
    if _FAMILY_FORBIDDEN_CHARS_RE.search(s):
        return None, "家族名不能包含切分符、括号、引号或换行"
    if s[0] in _FAMILY_STRIP_CHARS or s[-1] in _FAMILY_STRIP_CHARS:
        return None, "家族名首尾不能包含会被归一化剥离的标点符号"
    builtin_all = _match_all_builtin_families(s)
    if len(builtin_all) > 1:
        return None, f"家族名 {s!r} 同时命中多个内置家族 {sorted(builtin_all)}"
    builtin_canon, is_exact = _match_builtin_family(s)
    if builtin_canon is not None:
        if allow_builtin_extend and is_exact:
            return builtin_canon, ""
        return None, f"家族名 {s!r} 与内置家族 {builtin_canon!r} 冲突"
    return s, ""


def _validate_custom_family_alias(
    raw: Any,
    *,
    target_canon: str | None = None,
) -> tuple[str | None, str]:
    if not isinstance(raw, str):
        return None, "别名须为字符串"
    if _has_unicode_cf(raw):
        return None, f"别名 {raw!r} 禁止包含零宽/不可见格式控制字符（Unicode Cf）"
    s = _nfkc_strip(raw)
    if not s:
        return None, "别名不能为空"
    if _FAMILY_PLACEHOLDER_RE.search(s):
        return None, "别名不能为占位符"
    if s.casefold() in UNKNOWN_TOKENS:
        return None, f"禁止使用空/未知保留词 {s!r}"
    if _FAMILY_FORBIDDEN_CHARS_RE.search(s):
        return None, "别名不能包含切分符、括号、引号或换行"
    if s[0] in _FAMILY_STRIP_CHARS or s[-1] in _FAMILY_STRIP_CHARS:
        return None, "别名首尾不能包含会被归一化剥离的标点符号"
    builtin_all = _match_all_builtin_families(s)
    if len(builtin_all) > 1:
        return None, f"别名 {s!r} 同时命中多个内置家族 {sorted(builtin_all)}"
    if len(builtin_all) == 1:
        builtin_canon = next(iter(builtin_all))
        if builtin_canon != target_canon:
            return None, f"别名 {s!r} 命中内置家族 {builtin_canon!r}，与目标家族 {target_canon!r} 冲突"
    return s, ""


def _parse_custom_families_dict(
    raw_cf: Any,
    *,
    strict: bool,
    allow_builtin_extend: bool = False,
    source_label: str = "custom_families",
) -> dict[str, list[str]]:
    """Validate and normalize a `{FamilyName: [alias1, ...]}` mapping.

    Always fails closed (`CUSTOM_FAMILY_ALIAS_CONFLICT`) on any intra-source cross-family
    name/alias collision (case-insensitive after NFKC, rejecting Cf).
    """
    if raw_cf is None:
        return {}
    if not isinstance(raw_cf, dict):
        if strict:
            raise SystemExit(f"[ERROR] {source_label} 须为 JSON 对象（规范家族名 -> 别名列表）。")
        return {}

    result: dict[str, list[str]] = {}
    canon_map: dict[str, str] = {}
    owner_map: dict[str, str] = {}
    for raw_k, raw_aliases in raw_cf.items():
        canon_k, k_err = _validate_custom_family_key(raw_k, allow_builtin_extend=allow_builtin_extend)
        if canon_k is None:
            if strict:
                raise SystemExit(f"[BLOCKED] {source_label} 键 {raw_k!r} 无效：{k_err}")
            continue
        ck = canon_k.casefold()
        if ck in canon_map:
            target_canon = canon_map[ck]
        elif ck in owner_map:
            prev_owner = owner_map[ck]
            raise SystemExit(
                f"[BLOCKED] CUSTOM_FAMILY_ALIAS_CONFLICT：{source_label} 家族名 {canon_k!r} "
                f"已被另一规范家族 {prev_owner!r} 占用为别名，拒绝派审。"
            )
        else:
            target_canon = canon_k
            canon_map[ck] = target_canon
            owner_map[ck] = target_canon

        if not isinstance(raw_aliases, list):
            if strict:
                raise SystemExit(f"[BLOCKED] {source_label}[{target_canon!r}] 须为字符串列表。")
            continue
        if len(raw_aliases) == 0:
            # Ignore empty alias lists during regex compilation/matching without failing load
            continue
        valid_aliases: list[str] = []
        seen_cf: set[str] = set()
        for raw_a in raw_aliases:
            clean_a, a_err = _validate_custom_family_alias(raw_a, target_canon=target_canon)
            if clean_a is None:
                if strict:
                    raise SystemExit(f"[BLOCKED] {source_label}[{target_canon!r}] 别名 {raw_a!r} 无效：{a_err}")
                continue
            ak = clean_a.casefold()
            prev_owner = owner_map.get(ak)
            if prev_owner is not None and prev_owner.casefold() != target_canon.casefold():
                raise SystemExit(
                    f"[BLOCKED] CUSTOM_FAMILY_ALIAS_CONFLICT：{source_label} 别名 {clean_a!r} "
                    f"在 {prev_owner!r} 与 {target_canon!r} 间冲突，拒绝派审。"
                )
            if ak not in seen_cf:
                seen_cf.add(ak)
                owner_map[ak] = target_canon
                valid_aliases.append(clean_a)
        if not valid_aliases:
            if strict:
                raise SystemExit(f"[BLOCKED] {source_label}[{target_canon!r}] 至少需要 1 个有效别名。")
            continue
        if target_canon in result:
            existing_cf = {x.casefold() for x in result[target_canon]}
            for a in valid_aliases:
                if a.casefold() not in existing_cf:
                    result[target_canon].append(a)
                    existing_cf.add(a.casefold())
        else:
            result[target_canon] = valid_aliases
    return result


def load_workspace_custom_families(ws: Path) -> dict[str, list[str]]:
    """Load validated `custom_families` from `<workspace>/handoff_config.json` (fail-closed on invalid/Cf/UNKNOWN/conflicts)."""
    hc_path = ws / "handoff_config.json"
    if not hc_path.is_file():
        return {}
    try:
        raw = json.loads(hc_path.read_bytes().decode("utf-8-sig"))
    except Exception as exc:
        raise SystemExit(f"[BLOCKED] 工作区 {hc_path} JSON 解析失败：{exc}") from exc
    if not isinstance(raw, dict):
        raise SystemExit(f"[BLOCKED] 工作区 {hc_path} 顶层须为 JSON 对象。")
    if "custom_families" not in raw or raw.get("custom_families") is None:
        return {}
    return _parse_custom_families_dict(
        raw.get("custom_families"),
        strict=True,
        allow_builtin_extend=True,
        source_label=f"{hc_path.name}.custom_families",
    )


def merge_custom_families(
    primary: dict[str, list[str]],
    secondary: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Merge two custom_families maps with order-independent fail-closed cross-family conflict detection.

    Matches `--sync-handoff-config`'s criterion: builds a case-insensitive ownership map across
    canonical family names AND all aliases (NFKC-normalized, rejecting Cf). Any token claimed by
    two distinct canonical families (within either source or across sources) immediately raises
    `[BLOCKED] CUSTOM_FAMILY_ALIAS_CONFLICT` before reviewer selection or locking.
    """
    merged: dict[str, list[str]] = {}
    canon_map: dict[str, str] = {}
    owner_map: dict[str, str] = {}

    def _ingest_source(src: dict[str, list[str]], src_label: str) -> None:
        if not isinstance(src, dict):
            raise SystemExit(f"[BLOCKED] {src_label} 须为 JSON 对象。")
        for raw_canon, raw_aliases in src.items():
            if not isinstance(raw_canon, str) or _has_unicode_cf(raw_canon):
                raise SystemExit(
                    f"[BLOCKED] {src_label} 家族名非法或包含零宽/不可见格式控制字符（Unicode Cf）：{raw_canon!r}"
                )
            c_norm = _nfkc_strip(raw_canon)
            if not c_norm or _is_reserved_unknown(c_norm):
                raise SystemExit(f"[BLOCKED] {src_label} 家族名非法或为 UNKNOWN 保留词：{raw_canon!r}")
            c_cf = c_norm.casefold()
            if c_cf in canon_map:
                target_canon = canon_map[c_cf]
            elif c_cf in owner_map:
                prev = owner_map[c_cf]
                raise SystemExit(
                    f"[BLOCKED] CUSTOM_FAMILY_ALIAS_CONFLICT：家族名 {c_norm!r}（来自 {src_label}）"
                    f"已被另一规范家族 {prev!r} 占用为别名，拒绝派审。"
                )
            else:
                target_canon = c_norm
                canon_map[c_cf] = target_canon
                owner_map[c_cf] = target_canon

            if not isinstance(raw_aliases, list):
                raise SystemExit(f"[BLOCKED] {src_label}[{target_canon!r}] 须为别名列表。")
            target_list = merged.setdefault(target_canon, [])
            existing_aliases_cf = {x.casefold() for x in target_list}
            for raw_a in raw_aliases:
                if not isinstance(raw_a, str) or _has_unicode_cf(raw_a):
                    raise SystemExit(
                        f"[BLOCKED] {src_label}[{target_canon!r}] 别名非法或包含零宽/不可见格式控制字符（Unicode Cf）：{raw_a!r}"
                    )
                a_norm = _nfkc_strip(raw_a)
                if not a_norm or _is_reserved_unknown(a_norm):
                    raise SystemExit(
                        f"[BLOCKED] {src_label}[{target_canon!r}] 别名非法或为 UNKNOWN 保留词：{raw_a!r}"
                    )
                a_cf = a_norm.casefold()
                prev = owner_map.get(a_cf)
                if prev is not None and prev.casefold() != target_canon.casefold():
                    raise SystemExit(
                        f"[BLOCKED] CUSTOM_FAMILY_ALIAS_CONFLICT：别名 {a_norm!r} 同时归属于规范家族 "
                        f"{prev!r} 与 {target_canon!r}（与 --sync-handoff-config 同口径硬阻断），拒绝派审。"
                    )
                owner_map[a_cf] = target_canon
                if a_cf not in existing_aliases_cf:
                    target_list.append(a_norm)
                    existing_aliases_cf.add(a_cf)
            if not target_list:
                merged.pop(target_canon, None)

    _ingest_source(primary, "review-assistants.custom_families")
    _ingest_source(secondary, "workspace.handoff_config.custom_families")
    return merged


def _coerce_custom_families(
    extra_families: dict[str, Any] | None,
) -> dict[str, list[str]]:
    """Accept both v2 `{Family: [aliases]}` and legacy flat `{alias_lower: Family}` maps."""
    if not extra_families or not isinstance(extra_families, dict):
        return {}
    out: dict[str, list[str]] = {}
    for k, v in extra_families.items():
        if isinstance(v, list):
            canon = str(k).strip()
            if not canon or canon.lower() in UNKNOWN_TOKENS:
                continue
            vals = [str(x).strip() for x in v if isinstance(x, str) and str(x).strip()]
            if vals:
                out.setdefault(canon, []).extend(vals)
        elif isinstance(v, str):
            alias = str(k).strip()
            canon = v.strip()
            if not canon or canon.lower() in UNKNOWN_TOKENS:
                continue
            out.setdefault(canon, [])
            if alias and alias.lower() not in UNKNOWN_TOKENS:
                out[canon].append(alias)
            if not out[canon]:
                out[canon].append(canon)
    return out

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

    raw_version = raw.get("version", 1)
    if isinstance(raw_version, bool) or not isinstance(raw_version, int) or raw_version not in (1, 2):
        raise SystemExit(f"[ERROR] 配置文件 version 无效（仅支持 1 或 2）：{raw_version!r}（{cfg_path}）")

    custom_families: dict[str, list[str]] = _parse_custom_families_dict(
        raw.get("custom_families"),
        strict=True,
        allow_builtin_extend=False,
        source_label=f"{cfg_path.name}.custom_families",
    )

    assistants: dict[str, dict[str, Any]] = {}
    aliases: dict[str, str] = {}

    for key, item in raw["assistants"].items():
        if not isinstance(item, dict):
            continue
        aid = _validate_clean_str_field(
            item.get("id") if item.get("id") is not None else key,
            f"助手配置 {key!r} 的 id",
            required=True,
            forbid_unknown=True,
        )
        assert aid is not None
        uid = _validate_clean_str_field(
            item.get("uid") if item.get("uid") is not None else f"ai-{aid}",
            f"助手配置 {key!r} 的 uid",
            required=True,
            forbid_unknown=True,
        )
        assert uid is not None
        name = _validate_clean_str_field(
            item.get("name") if item.get("name") is not None else aid,
            f"助手配置 {key!r} 的 name",
            required=True,
            forbid_unknown=True,
        )
        assert name is not None
        family_raw_orig = item.get("family")
        if not isinstance(family_raw_orig, str):
            raise SystemExit(f"[ERROR] 助手配置 {key!r} 缺少有效的字符串 family 字段。")
        if _has_unicode_cf(family_raw_orig):
            raise SystemExit(
                f"[ERROR] 助手配置 {key!r} 的 family 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{family_raw_orig!r}"
            )
        family_raw = _nfkc_strip(family_raw_orig)
        family_unwrapped = _unwrap_alias_token(family_raw)
        if not aid or not family_raw:
            raise SystemExit(f"[ERROR] 助手配置 {key!r} 缺少 id 或 family 字段。")
        if (
            _is_reserved_unknown(family_raw)
            or not family_unwrapped
            or _is_reserved_unknown(family_unwrapped)
        ):
            raise SystemExit(f"[ERROR] 助手配置 {key!r} 的 family 无效：{family_raw_orig!r}")

        # Support legacy v1 parenthetical labels like "OpenAI (GPT)" / "智谱 (GLM)" ONLY when unambiguous
        paren_canon, paren_err = _resolve_v1_parenthetical_family(family_raw, custom_families)
        if paren_err:
            raise SystemExit(f"[ERROR] 助手配置 {key!r} 的 family 无效：{family_raw_orig!r}（{paren_err}）")
        if paren_canon is not None:
            family = paren_canon
        else:
            if _FAMILY_FORBIDDEN_CHARS_RE.search(family_raw):
                raise SystemExit(f"[ERROR] 助手配置 {key!r} 的 family 无效：{family_raw_orig!r}")
            all_fams = detect_all_families_in_text(family_raw, extra_families=custom_families)
            if len(all_fams) > 1:
                raise SystemExit(
                    f"[ERROR] 助手配置 {key!r} 的 family {family_raw_orig!r} 同时命中多个冲突家族 {sorted(all_fams)}。"
                )
            if len(all_fams) == 1:
                family = next(iter(all_fams))
            else:
                # v1 backward compatibility: accept a clean undeclared custom family name on an assistant entry
                clean_k, k_err = _validate_custom_family_key(family_raw, allow_builtin_extend=True)
                if clean_k is None:
                    raise SystemExit(f"[ERROR] 助手配置 {key!r} 的 family 无效：{family_raw_orig!r}（{k_err}）")
                family = clean_k
                custom_families.setdefault(family, [family])

        raw_pf = item.get("prompt_fallback")
        pf: dict[str, Any] = dict(raw_pf) if isinstance(raw_pf, dict) else {}
        pf_source_clean = _validate_clean_str_field(
            pf.get("source"),
            f"助手配置 {key!r} 的 prompt_fallback.source",
            required=False,
            forbid_unknown=True,
        )
        item_source_clean = _validate_clean_str_field(
            item.get("source"),
            f"助手配置 {key!r} 的 source",
            required=False,
            forbid_unknown=True,
        )
        primary_source = pf_source_clean or item_source_clean
        if primary_source:
            pf["source"] = primary_source

        raw_fallbacks = item.get("fallbacks")
        raw_sources = item.get("sources")
        fallbacks: list[dict[str, Any]] = []
        if raw_fallbacks is not None and not isinstance(raw_fallbacks, list):
            raise SystemExit(
                f"[ERROR] 助手配置 {key!r} 的 fallbacks 须为列表。"
            )
        if isinstance(raw_fallbacks, list) and len(raw_fallbacks) > 0:
            for idx, fb_item in enumerate(raw_fallbacks):
                if not isinstance(fb_item, dict):
                    raise SystemExit(
                        f"[ERROR] 助手配置 {key!r} 的 fallbacks[{idx}] 须为 JSON 对象。"
                    )
                fb_copy = dict(fb_item)
                if fb_copy.get("source") is None or (isinstance(fb_copy.get("source"), str) and fb_copy["source"] == ""):
                    fb_copy["source"] = f"fallback-{idx}"
                fallbacks.append(fb_copy)
        elif isinstance(raw_sources, list) and len(raw_sources) > 0:
            source_dicts = [dict(s) for s in raw_sources if isinstance(s, dict)]
            if source_dicts:
                def _clean_source_entry_label(s_entry: dict[str, Any], idx_label: int) -> str | None:
                    s_clean = _validate_clean_str_field(
                        s_entry.get("source"),
                        f"助手配置 {key!r} 的 sources[{idx_label}].source",
                        required=False,
                        forbid_unknown=True,
                    )
                    n_clean = _validate_clean_str_field(
                        s_entry.get("name"),
                        f"助手配置 {key!r} 的 sources[{idx_label}].name",
                        required=False,
                        forbid_unknown=True,
                    )
                    return s_clean or n_clean

                if not pf.get("agent") and not pf.get("assistant"):
                    first_src = source_dicts[0]
                    pf.update(first_src)
                    first_label = _clean_source_entry_label(first_src, 0)
                    if first_label:
                        primary_source = first_label
                        pf["source"] = first_label
                    for idx, fb_item in enumerate(source_dicts[1:]):
                        fb_label = _clean_source_entry_label(fb_item, idx + 1)
                        fb_item["source"] = fb_label or f"fallback-{idx}"
                        fallbacks.append(fb_item)
                else:
                    for idx, fb_item in enumerate(source_dicts):
                        fb_src = _clean_source_entry_label(fb_item, idx) or ""
                        if (
                            primary_source
                            and fb_src.lower() == primary_source.lower()
                            and fb_item.get("model") == pf.get("model")
                            and fb_item.get("agent") == pf.get("agent")
                        ):
                            continue
                        fb_item["source"] = fb_src or f"fallback-{len(fallbacks)}"
                        fallbacks.append(fb_item)

        # Fail-closed validation of delivery identifiers (agent/model/assistant) on load
        pf_agent_clean = _validate_clean_str_field(
            pf.get("agent"),
            f"助手配置 {key!r} 的 prompt_fallback.agent",
            required=False,
            forbid_unknown=True,
            forbid_internal_whitespace=True,
        )
        if pf.get("agent") is not None:
            pf["agent"] = pf_agent_clean
        pf_model_clean = _validate_clean_str_field(
            pf.get("model"),
            f"助手配置 {key!r} 的 prompt_fallback.model",
            required=False,
            forbid_unknown=True,
            forbid_internal_whitespace=True,
        )
        if pf.get("model") is not None:
            pf["model"] = pf_model_clean
        pf_asst_clean = _validate_clean_str_field(
            pf.get("assistant"),
            f"助手配置 {key!r} 的 prompt_fallback.assistant",
            required=False,
            forbid_unknown=True,
        )
        if pf.get("assistant") is not None:
            pf["assistant"] = pf_asst_clean

        for fb_idx, fb_item in enumerate(fallbacks):
            fb_agent_clean = _validate_clean_str_field(
                fb_item.get("agent"),
                f"助手配置 {key!r} 的 fallbacks[{fb_idx}].agent",
                required=False,
                forbid_unknown=True,
                forbid_internal_whitespace=True,
            )
            if fb_item.get("agent") is not None:
                fb_item["agent"] = fb_agent_clean
            fb_model_clean = _validate_clean_str_field(
                fb_item.get("model"),
                f"助手配置 {key!r} 的 fallbacks[{fb_idx}].model",
                required=False,
                forbid_unknown=True,
                forbid_internal_whitespace=True,
            )
            if fb_item.get("model") is not None:
                fb_item["model"] = fb_model_clean
            fb_asst_clean = _validate_clean_str_field(
                fb_item.get("assistant"),
                f"助手配置 {key!r} 的 fallbacks[{fb_idx}].assistant",
                required=False,
                forbid_unknown=True,
            )
            if fb_item.get("assistant") is not None:
                fb_item["assistant"] = fb_asst_clean

        entry = {
            "id": aid,
            "uid": uid,
            "name": name,
            "family": family,
            "source": primary_source,
            "prompt_fallback": pf,
            "fallbacks": fallbacks,
        }
        assistants[aid.lower()] = entry

        cfg_aliases = item.get("aliases")
        if cfg_aliases is not None:
            if not isinstance(cfg_aliases, list):
                raise SystemExit(f"[BLOCKED] 助手配置 {key!r} 的 aliases 须为字符串列表。")
            for al in cfg_aliases:
                if not isinstance(al, str):
                    raise SystemExit(f"[BLOCKED] 助手配置 {key!r} 的 aliases 元素须为字符串：{al!r}")
                if _has_unicode_cf(al):
                    raise SystemExit(
                        f"[BLOCKED] 助手配置 {key!r} 的 aliases 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{al!r}"
                    )
                nfkc_al = _nfkc_strip(al)
                stripped_al = _unwrap_alias_token(nfkc_al)
                if not nfkc_al or not stripped_al or _is_reserved_unknown(nfkc_al) or _is_reserved_unknown(stripped_al):
                    raise SystemExit(
                        f"[BLOCKED] 助手配置 {key!r} 的 aliases 包含空值、纯空白或 UNKNOWN 保留词：{al!r}"
                    )
                aliases.setdefault(stripped_al.casefold(), aid.lower())

        for auto_al in (key, aid, uid, name):
            cleaned = clean_alias(str(auto_al))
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
        "version": raw_version,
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
    if not raw or not isinstance(raw, str):
        return ""
    if _has_unicode_cf(raw):
        return ""
    nfkc_raw = _nfkc_strip(raw)
    if not nfkc_raw:
        return ""
    stripped = _unwrap_alias_token(nfkc_raw)
    if not stripped or _is_reserved_unknown(nfkc_raw) or _is_reserved_unknown(stripped):
        return ""
    return stripped.casefold()


def norm_reviewer(raw: str | None, cfg: dict[str, Any]) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise SystemExit(f"[BLOCKED] 复核助手标识须为字符串：{raw!r}")
    if _has_unicode_cf(raw):
        raise SystemExit(
            f"[BLOCKED] 复核助手标识禁止包含零宽/不可见格式控制字符（Unicode Cf）：{raw!r}"
        )
    if raw == "":
        return None
    nfkc_raw = _nfkc_strip(raw)
    if not nfkc_raw:
        raise SystemExit(f"[BLOCKED] 复核助手标识不能为空白字符串：{raw!r}")
    stripped = _unwrap_alias_token(nfkc_raw)
    if not stripped or _is_reserved_unknown(nfkc_raw) or _is_reserved_unknown(stripped):
        raise SystemExit(
            f"[BLOCKED] 复核助手标识非法（空或 UNKNOWN 保留词）：{raw!r}"
        )
    return cfg["aliases"].get(stripped.casefold())


def find_card(workspace: Path, card_id: str, *, expand_unc: bool = False) -> Path:
    pattern = re.compile(rf"^{re.escape(card_id)}(?:[_\-\s\.]|$)", re.IGNORECASE)
    candidates: list[Path] = []
    search_dirs: list[Path] = [Path("文档") / "任务卡", Path("任务卡")]

    # Respect optional handoff_config.json docs_dir / cards_dir if present
    hc_path = workspace / "handoff_config.json"
    if hc_path.is_file():
        try:
            hc = json.loads(hc_path.read_bytes().decode("utf-8-sig"))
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
                    candidates.append(display_path(f, expand_unc=expand_unc))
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


def detect_all_families_in_text(
    text: str,
    extra_families: dict[str, Any] | None = None,
) -> set[str]:
    """Non-short-circuit scan for ALL matching built-in 14 + custom families in a string."""
    norm = _nfkc_strip(text)
    if not norm:
        return set()
    found: set[str] = _match_all_builtin_families(norm)
    cf_map = _coerce_custom_families(extra_families)
    if cf_map:
        entries: list[tuple[str, int, str]] = []
        for canon, aliases in cf_map.items():
            entries.append((canon, 0, canon))
            for a in aliases:
                entries.append((a, 1, canon))
        norm_cf = norm.casefold()
        scan_text = norm
        for tok, _, canon in sorted(entries, key=lambda e: (-len(e[0]), e[1])):
            tok_norm = _nfkc_strip(tok)
            if not tok_norm:
                continue
            if norm_cf == tok_norm.casefold():
                found.add(canon)
                continue
            pat_c = re.compile(_custom_token_pattern(tok_norm), re.I)
            if pat_c.search(scan_text):
                found.add(canon)
                scan_text = pat_c.sub(" ", scan_text)
    return found


def _is_exact_family_token(
    token: str,
    extra_families: dict[str, Any] | None = None,
) -> bool:
    norm = _nfkc_strip(token)
    if not norm:
        return False
    _, is_exact = _match_builtin_family(norm)
    if is_exact:
        return True
    cf_map = _coerce_custom_families(extra_families)
    norm_cf = norm.casefold()
    for canon, aliases in cf_map.items():
        if norm_cf == _nfkc_strip(canon).casefold():
            return True
        for a in aliases:
            if norm_cf == _nfkc_strip(a).casefold():
                return True
    return False


def _resolve_v1_parenthetical_family(
    raw: str,
    extra_families: dict[str, Any] | None = None,
) -> tuple[str | None, str]:
    """Compat for v1 parenthetical family labels like 'OpenAI (GPT)' / '智谱 (GLM)'.

    Returns (canonical_family, error_msg). If input is not parenthetical, returns (None, '').
    Rejects whenever outer or inner is empty/UNKNOWN/forbidden/unresolvable or they disagree.
    """
    norm = _nfkc_strip(raw)
    if "(" not in norm and ")" not in norm:
        return None, ""
    m = _V1_PAREN_FAMILY_RE.match(norm)
    if not m:
        return None, "括号格式非法或存在嵌套/多余括号"
    outer = m.group(1).strip()
    inner = m.group(2).strip()
    if _is_reserved_unknown(outer) or _is_reserved_unknown(inner):
        return None, "括号内外均不允许为空或 UNKNOWN 保留词"
    if _FAMILY_FORBIDDEN_CHARS_RE.search(outer) or _FAMILY_FORBIDDEN_CHARS_RE.search(inner):
        return None, "括号内外均不允许包含非法分隔符或嵌套括号"
    outer_fams = detect_all_families_in_text(outer, extra_families=extra_families)
    inner_fams = detect_all_families_in_text(inner, extra_families=extra_families)
    if len(outer_fams) != 1 or len(inner_fams) != 1:
        return None, f"括号内外无法唯一归属单一已知家族（outer={sorted(outer_fams)}, inner={sorted(inner_fams)}）"
    outer_fam = next(iter(outer_fams))
    inner_fam = next(iter(inner_fams))
    if outer_fam.casefold() != inner_fam.casefold():
        return None, f"括号内外归属冲突（{outer_fam} != {inner_fam}）"
    return outer_fam, ""


def inspect_model_families(
    model_name: str,
    extra_families: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Separate gateway/source prefix from leaf model segment and scan all matching families fail-closed."""
    norm = _nfkc_strip(model_name)
    unwrapped_norm = _unwrap_alias_token(norm)
    if _is_reserved_unknown(norm) or not unwrapped_norm or _is_reserved_unknown(unwrapped_norm):
        return {
            "valid_model_str": False,
            "reason": "empty_or_reserved_unknown",
            "all_families": set(),
            "prefix_families": set(),
            "leaf_families": set(),
            "derived_family": None,
            "ambiguous": False,
        }

    segments = [seg.strip() for seg in norm.split("/") if seg.strip()]
    if not segments:
        return {
            "valid_model_str": False,
            "reason": "empty_segments",
            "all_families": set(),
            "prefix_families": set(),
            "leaf_families": set(),
            "derived_family": None,
            "ambiguous": False,
        }

    leaf = segments[-1]
    prefixes = segments[:-1]
    colon_leaf = leaf.rsplit(":", 1)[-1].strip() if ":" in leaf else leaf
    unwrapped_leaf = _unwrap_alias_token(leaf)
    unwrapped_colon_leaf = _unwrap_alias_token(colon_leaf)
    if (
        _is_reserved_unknown(leaf)
        or _is_reserved_unknown(colon_leaf)
        or not unwrapped_leaf
        or _is_reserved_unknown(unwrapped_leaf)
        or not unwrapped_colon_leaf
        or _is_reserved_unknown(unwrapped_colon_leaf)
    ):
        return {
            "valid_model_str": False,
            "reason": "leaf_reserved_unknown",
            "all_families": set(),
            "prefix_families": set(),
            "leaf_families": set(),
            "derived_family": None,
            "ambiguous": False,
        }

    full_fams = detect_all_families_in_text(norm, extra_families=extra_families)
    leaf_fams = detect_all_families_in_text(leaf, extra_families=extra_families)
    prefix_fams: set[str] = set()
    for p_seg in prefixes:
        prefix_fams |= detect_all_families_in_text(p_seg, extra_families=extra_families)
    all_fams = full_fams | leaf_fams | prefix_fams

    if len(all_fams) > 1:
        return {
            "valid_model_str": True,
            "reason": "multi_family_conflict",
            "all_families": all_fams,
            "prefix_families": prefix_fams,
            "leaf_families": leaf_fams,
            "derived_family": None,
            "ambiguous": True,
        }

    derived: str | None = None
    if len(leaf_fams) == 1:
        derived = next(iter(leaf_fams))
    elif len(all_fams) == 1:
        if not prefixes:
            derived = next(iter(all_fams))
        elif any(_is_exact_family_token(p_seg, extra_families) for p_seg in prefixes):
            derived = next(iter(all_fams))
        else:
            # Gateway/source prefix matched a family token, but leaf model segment is unidentifiable
            derived = None

    return {
        "valid_model_str": True,
        "reason": "ok" if derived is not None else "unidentifiable_model",
        "all_families": all_fams,
        "prefix_families": prefix_fams,
        "leaf_families": leaf_fams,
        "derived_family": derived,
        "ambiguous": False,
    }


def normalize_family_token(
    token: str,
    extra_families: dict[str, Any] | None = None,
) -> str:
    cleaned = _nfkc_strip(token).strip(_FAMILY_STRIP_CHARS).strip()
    if not cleaned:
        return "UNKNOWN"
    low = cleaned.casefold()
    if low in UNKNOWN_TOKENS or _FAMILY_PLACEHOLDER_RE.search(cleaned):
        return "UNKNOWN"

    matched = detect_all_families_in_text(cleaned, extra_families=extra_families)
    if len(matched) == 1:
        return next(iter(matched))
    return "UNKNOWN"


def model_to_family(
    model_name: str,
    extra_families: dict[str, Any] | None = None,
) -> str:
    if not model_name or not _nfkc_strip(model_name):
        return "UNKNOWN"
    info = inspect_model_families(model_name, extra_families=extra_families)
    if not info["valid_model_str"] or info["ambiguous"] or info["derived_family"] is None:
        return "UNKNOWN"
    return str(info["derived_family"])


def _split_family_expr(expr: str) -> list[str]:
    parts = re.split(r"[+＋、,，/;&|｜]+", expr)
    return [p.strip() for p in parts if p.strip()]


def detect_families(
    executor_line: str,
    extra_families: dict[str, Any] | None = None,
) -> set[str]:
    """Extract ALL model families from the executor handoff line without short-circuiting."""
    if not executor_line or not executor_line.strip():
        return set()

    # 1. Explicit `家族：【...】` or `家族：[...]`
    m_br = re.search(r"(?:模型)?家族[：:\s]*[【\[]([^】\]]*)[】\]]", executor_line)
    if m_br:
        inner = m_br.group(1).strip()
        if not inner:
            return set()
        tokens = _split_family_expr(inner)
        return {normalize_family_token(tok, extra_families) for tok in tokens} if tokens else set()

    # 2. Explicit `家族：...` or `家族 ...` without brackets.
    #    Allow `/` inside multi-family expressions (e.g. `家族：Google/Anthropic`), while stopping
    #    at pipe/semicolon/closing-paren OR `/ <metadata keyword> [value]` (even without colon!)
    #    OR `/ YYYY-MM-DD` OR `<space> <metadata keyword>[: ]`.
    m_plain = re.search(r"(?:模型)?家族[：:\s]+(.+)$", executor_line)
    if m_plain:
        rest = m_plain.group(1)
        inner = _UNBRACKETED_FAMILY_STOP_RE.split(rest, maxsplit=1)[0].strip()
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

    # 4. Fallback: non-short-circuit scan of entire executor line (token-bounded, longest-first for custom)
    found: set[str] = set()
    for fam, pat in FAMILY_ALIAS_PATTERNS:
        if pat.search(executor_line):
            found.add(fam)
    cf_map = _coerce_custom_families(extra_families)
    if cf_map:
        entries: list[tuple[str, int, str]] = []
        for canon, aliases in cf_map.items():
            entries.append((canon, 0, canon))
            for a in aliases:
                entries.append((a, 1, canon))
        scan_text = executor_line
        for tok, _, canon in sorted(entries, key=lambda e: (-len(e[0]), e[1])):
            pat_c = re.compile(_custom_token_pattern(tok), re.I)
            if pat_c.search(scan_text):
                found.add(canon)
                scan_text = pat_c.sub(" ", scan_text)
    if re.search(r"\bunknown\b|未知|待填", executor_line, re.I):
        found.add("UNKNOWN")
    return found


def extract_snapshot_ref(executor_line: str) -> str | None:
    m = re.search(
        r"(?:Swarm\s*快照|成员快照|子代理快照|模型快照|swarm_snapshot|member_snapshot|snapshot)"
        r"[：:\s]*[`\"'「【\[]?([^｜|；;）\)\r\n`\"'」】\]]+)[`\"'」】\]]?",
        executor_line,
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    val = re.split(r"[ \t]+/[ \t]+", m.group(1), maxsplit=1)[0]
    val = val.strip().strip("`\"'“”()（）[]【】")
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
    extra_families: dict[str, Any] | None = None,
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
            f"[BLOCKED] 任务卡 Markdown 存在跨代码围栏的 HTML 注释歧义（{exc}），为防止围栏伪造，拒绝触发独立复核。"
        )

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


def _parse_excluded_reviewers(
    exclude_raw: list[str] | None,
    cfg: dict[str, Any],
) -> set[str]:
    if not exclude_raw:
        return set()
    assistants = cfg["assistants"]
    avail_names = " / ".join(f"{v['id']}({v['name']})" for v in assistants.values())
    excluded: set[str] = set()
    for chunk in exclude_raw:
        if not chunk:
            continue
        for tok in re.split(r"[,，]+", str(chunk)):
            t = tok.strip()
            if not t:
                continue
            resolved = norm_reviewer(t, cfg)
            if not resolved:
                raise SystemExit(
                    f"[ERROR] 无法识别 --exclude-reviewer={t!r}，当前配置可选：{avail_names}。"
                )
            excluded.add(resolved)
    return excluded


def choose_reviewer(
    cli_reviewer: str | None,
    card_override: str | None,
    product_type: str,
    effective_exec_fams: set[str],
    cfg: dict[str, Any],
    *,
    next_reviewer: bool = False,
    exclude_reviewers: list[str] | None = None,
) -> tuple[dict[str, Any], str]:
    exec_fams_lower = {f.lower() for f in effective_exec_fams}
    assistants = cfg["assistants"]
    avail_names = " / ".join(f"{v['id']}({v['name']})" for v in assistants.values())
    excluded_ids = _parse_excluded_reviewers(exclude_reviewers, cfg)

    is_prose = any(h in product_type for h in cfg["prose_keywords"])
    base_order = list(cfg["prose_order"] if is_prose else cfg["code_order"])

    def _is_eligible(aid: str) -> bool:
        if aid in excluded_ids:
            return False
        cand = assistants[aid]
        fam = _nfkc_strip(str(cand.get("family") or ""))
        if _is_reserved_unknown(fam):
            return False
        return fam.lower() not in exec_fams_lower

    def _order_after(anchor_id: str) -> list[str]:
        if anchor_id in base_order:
            idx = base_order.index(anchor_id)
            return base_order[idx + 1 :] + base_order[:idx]
        return [k for k in base_order if k != anchor_id]

    def _pick_next_cross_family(anchor_id: str, candidates: list[str]) -> tuple[dict[str, Any], str]:
        anchor = assistants[anchor_id]
        anchor_fam = _nfkc_strip(str(anchor.get("family") or ""))
        skipped_same_fam: list[str] = []
        for key in candidates:
            if not _is_eligible(key):
                continue
            cand_fam = _nfkc_strip(str(assistants[key].get("family") or ""))
            if anchor_fam and cand_fam.lower() == anchor_fam.lower():
                skipped_same_fam.append(key)
                continue
            detail = f"next-reviewer(skipped={anchor_id},skipped_family={anchor_fam}"
            if skipped_same_fam:
                detail += f",skipped_same_family_as_primary={','.join(skipped_same_fam)}"
            detail += ")"
            return assistants[key], detail
        extra_hint = (
            f"（另有同家族候选 {skipped_same_fam} 因与被跳过助手 {anchor['name']}({anchor_fam}) 同家族被跳过）"
            if skipped_same_fam
            else ""
        )
        raise SystemExit(
            f"[BLOCKED] 使用 --next-reviewer 跳过 {anchor['name']}({anchor_fam}) 及其同家族助手后，"
            f"当前配置中已无与执行方家族集合 {sorted(effective_exec_fams)} 互斥的跨家族复核助手{extra_hint}。"
        )

    if cli_reviewer is not None and not cli_reviewer.strip():
        raise SystemExit(f"[BLOCKED] --reviewer 不能为空或纯空白：{cli_reviewer!r}")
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
        if next_reviewer:
            excluded_ids.add(explicit)
            return _pick_next_cross_family(explicit, _order_after(explicit))
        if explicit in excluded_ids:
            if cli_reviewer:
                raise SystemExit(
                    f"[BLOCKED] 指定复核助手 {assistants[explicit]['name']} 同时被 --exclude-reviewer 排除。"
                )
            for key in _order_after(explicit):
                if _is_eligible(key):
                    return assistants[key], f"auto-after-exclude(excluded={','.join(sorted(excluded_ids))})"
            raise SystemExit(
                f"[BLOCKED] 排除 {sorted(excluded_ids)} 后，当前配置中已无与执行方家族集合 "
                f"{sorted(effective_exec_fams)} 互斥的可用复核助手。"
            )
        chosen = assistants[explicit]
        chosen_fam = _nfkc_strip(str(chosen.get("family") or ""))
        if _is_reserved_unknown(chosen_fam):
            raise SystemExit(f"[BLOCKED] 指定复核助手 {chosen['name']} 的家族非法（UNKNOWN）。")
        if chosen_fam.lower() in exec_fams_lower:
            raise SystemExit(
                f"[BLOCKED] 家族互斥拦阻：执行方参与家族集合为 {sorted(effective_exec_fams)}，"
                f"与指定复核助手 {chosen['name']}({chosen_fam}) 发生家族碰撞！"
            )
        return chosen, source

    eligible = [key for key in base_order if _is_eligible(key)]
    if next_reviewer:
        if not eligible:
            raise SystemExit(
                f"[BLOCKED] 使用 --next-reviewer 跳过默认复核助手（none）后，"
                f"当前配置中已无与执行方家族集合 {sorted(effective_exec_fams)} 互斥的可用复核助手。"
            )
        primary_id = eligible[0]
        excluded_ids.add(primary_id)
        return _pick_next_cross_family(primary_id, eligible[1:])

    if eligible:
        if excluded_ids:
            return assistants[eligible[0]], f"auto-after-exclude(excluded={','.join(sorted(excluded_ids))})"
        return assistants[eligible[0]], f"auto({product_type or 'default'})"

    raise SystemExit(
        f"[BLOCKED] 当前配置中没有与执行方家族集合 {sorted(effective_exec_fams)} 互斥的复核助手。"
    )


def _validate_explicit_source_family(
    raw_fam: Any,
    source_label: str,
    extra_families: dict[str, Any] | None = None,
) -> str | None:
    """Validate optional explicit `family` declared on primary prompt_fallback or fallback entry."""
    if raw_fam is None:
        return None
    if not isinstance(raw_fam, str):
        raise SystemExit(f"[BLOCKED] 所选来源 {source_label!r} 的显式 family 字段须为字符串。")
    if _has_unicode_cf(raw_fam):
        raise SystemExit(
            f"[BLOCKED] 所选来源 {source_label!r} 的显式 family={raw_fam!r} 禁止包含零宽/不可见格式控制字符（Unicode Cf），拒绝放行。"
        )
    norm = _nfkc_strip(raw_fam)
    unwrapped = _unwrap_alias_token(norm)
    if not norm or not unwrapped or _is_reserved_unknown(norm) or _is_reserved_unknown(unwrapped):
        raise SystemExit(
            f"[BLOCKED] 所选来源 {source_label!r} 的显式 family={raw_fam!r} 为空或 UNKNOWN 保留词，拒绝放行。"
        )
    paren_canon, paren_err = _resolve_v1_parenthetical_family(norm, extra_families)
    if paren_err:
        raise SystemExit(
            f"[BLOCKED] 所选来源 {source_label!r} 的显式 family={raw_fam!r} 非法：{paren_err}。"
        )
    if paren_canon is not None:
        return paren_canon
    if _FAMILY_FORBIDDEN_CHARS_RE.search(norm):
        raise SystemExit(
            f"[BLOCKED] 所选来源 {source_label!r} 的显式 family={raw_fam!r} 包含非法字符，拒绝放行。"
        )
    matched = detect_all_families_in_text(norm, extra_families=extra_families)
    if len(matched) > 1:
        raise SystemExit(
            f"[BLOCKED] 所选来源 {source_label!r} 的显式 family={raw_fam!r} 同时命中多个家族 {sorted(matched)}，拒绝放行。"
        )
    if len(matched) == 0:
        raise SystemExit(
            f"[BLOCKED] 所选来源 {source_label!r} 的显式 family={raw_fam!r} 无法识别（UNKNOWN / 未注册家族），拒绝放行。"
        )
    return next(iter(matched))


def resolve_delivery_source(
    chosen: dict[str, Any],
    fallback_source_arg: str | None,
    effective_exec_fams: set[str],
    extra_families: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str, bool, int | None]:
    """Resolve active prompt_fallback target and provider source label with strict fail-closed family checks."""
    primary_pf = dict(chosen.get("prompt_fallback") or {})
    pf_src_clean = _validate_clean_str_field(
        primary_pf.get("source"),
        f"复核助手 {chosen['id']} 主来源的 source",
        required=False,
        forbid_unknown=True,
    )
    chosen_src_clean = _validate_clean_str_field(
        chosen.get("source"),
        f"复核助手 {chosen['id']} 的 source",
        required=False,
        forbid_unknown=True,
    )
    primary_source = pf_src_clean or chosen_src_clean or "primary"
    fallbacks: list[dict[str, Any]] = list(chosen.get("fallbacks") or [])

    active_pf: dict[str, Any]
    source_label: str
    is_fallback = False
    fallback_index: int | None = None

    if fallback_source_arg is None:
        active_pf = primary_pf
        source_label = primary_source
    else:
        if not isinstance(fallback_source_arg, str):
            raise SystemExit(f"[BLOCKED] --fallback-source 须为字符串：{fallback_source_arg!r}")
        if _has_unicode_cf(fallback_source_arg):
            raise SystemExit(
                f"[BLOCKED] --fallback-source 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{fallback_source_arg!r}"
            )
        if fallback_source_arg != "" and not fallback_source_arg.strip():
            raise SystemExit(f"[BLOCKED] --fallback-source 不能为空白字符串：{fallback_source_arg!r}")
        sel = _nfkc_strip(fallback_source_arg)
        if sel.lower() == "primary":
            active_pf = primary_pf
            source_label = primary_source
        elif not sel or sel.lower() == "next":
            if not fallbacks:
                raise SystemExit(
                    f"[BLOCKED] 复核助手 {chosen['id']} 未配置任何 fallbacks 备用来源，"
                    "无法使用 --fallback-source 切源。"
                )
            fallback_index = 0
            active_pf = dict(fallbacks[0])
            fb_src_clean = _validate_clean_str_field(
                active_pf.get("source"),
                f"复核助手 {chosen['id']} 备用来源[0] 的 source",
                required=False,
                forbid_unknown=True,
            )
            source_label = fb_src_clean or "fallback-0"
            is_fallback = True
        elif re.fullmatch(r"-?\d+", sel):
            idx = int(sel)
            if idx < 0 or idx >= len(fallbacks):
                raise SystemExit(
                    f"[BLOCKED] --fallback-source={sel!r} 超出范围（助手 {chosen['id']} "
                    f"共配置 {len(fallbacks)} 个备用来源）。"
                )
            fallback_index = idx
            active_pf = dict(fallbacks[idx])
            fb_src_clean = _validate_clean_str_field(
                active_pf.get("source"),
                f"复核助手 {chosen['id']} 备用来源[{idx}] 的 source",
                required=False,
                forbid_unknown=True,
            )
            source_label = fb_src_clean or f"fallback-{idx}"
            is_fallback = True
        else:
            explicit_primary = pf_src_clean or chosen_src_clean or ""
            if explicit_primary and explicit_primary.lower() == sel.lower():
                active_pf = primary_pf
                source_label = explicit_primary
            else:
                matched_idx: int | None = None
                for idx, fb in enumerate(fallbacks):
                    raw_fb_s = fb.get("source")
                    if isinstance(raw_fb_s, str) and not _has_unicode_cf(raw_fb_s):
                        fb_src = _nfkc_strip(raw_fb_s)
                        if fb_src and fb_src.lower() == sel.lower():
                            matched_idx = idx
                            break
                if matched_idx is None:
                    avail_sources = [primary_source] + [
                        str(fb.get("source") or f"fallback-{i}") for i, fb in enumerate(fallbacks)
                    ]
                    raise SystemExit(
                        f"[BLOCKED] 复核助手 {chosen['id']} 中未找到备用来源 {sel!r}"
                        f"（可选：{', '.join(avail_sources)}）。"
                    )
                fallback_index = matched_idx
                active_pf = dict(fallbacks[matched_idx])
                fb_src_clean = _validate_clean_str_field(
                    active_pf.get("source"),
                    f"复核助手 {chosen['id']} 备用来源[{matched_idx}] 的 source",
                    required=False,
                    forbid_unknown=True,
                )
                source_label = fb_src_clean or f"fallback-{matched_idx}"
                is_fallback = True

    source_label = _validate_clean_str_field(
        source_label,
        f"复核助手 {chosen['id']} 所选来源名",
        required=True,
        forbid_unknown=True,
    )
    assert source_label is not None

    # Validate active_pf string fields raw FIRST (reject Cf / whitespace-only / internal whitespace / reserved UNKNOWN)
    clean_agent = _validate_clean_str_field(
        active_pf.get("agent"),
        f"复核助手 {chosen['id']} 所选来源 {source_label!r} 的 agent",
        required=False,
        forbid_unknown=True,
        forbid_internal_whitespace=True,
    )
    clean_assistant = _validate_clean_str_field(
        active_pf.get("assistant"),
        f"复核助手 {chosen['id']} 所选来源 {source_label!r} 的 assistant",
        required=False,
        forbid_unknown=True,
    )
    # Inherit agent from primary only if fallback omits both agent and assistant
    if is_fallback and not clean_agent and not clean_assistant and primary_pf.get("agent") is not None:
        clean_agent = _validate_clean_str_field(
            primary_pf.get("agent"),
            f"复核助手 {chosen['id']} 主来源的 agent",
            required=False,
            forbid_unknown=True,
            forbid_internal_whitespace=True,
        )
    clean_effort = _validate_clean_str_field(
        active_pf.get("effort"),
        f"复核助手 {chosen['id']} 所选来源 {source_label!r} 的 effort",
        required=False,
        forbid_unknown=False,
    )
    clean_route = _validate_clean_str_field(
        active_pf.get("route"),
        f"复核助手 {chosen['id']} 所选来源 {source_label!r} 的 route",
        required=False,
        forbid_unknown=False,
    )

    # Fail-closed family & model identity verification (NEVER short-circuit, NEVER skip UNKNOWN!)
    reviewer_fam = _validate_clean_str_field(
        chosen.get("family"),
        f"复核助手 {chosen['id']} 的声明家族",
        required=True,
        forbid_unknown=True,
    )
    assert reviewer_fam is not None

    active_model = _validate_clean_str_field(
        active_pf.get("model"),
        f"复核助手 {chosen['id']} 所选来源 {source_label!r} 的 model",
        required=True,
        forbid_unknown=True,
        forbid_internal_whitespace=True,
    )
    assert active_model is not None

    model_info = inspect_model_families(active_model, extra_families=extra_families)
    if not model_info["valid_model_str"]:
        raise SystemExit(
            f"[BLOCKED] 复核助手 {chosen['id']} 所选来源 {source_label!r} 的模型 {active_model!r} "
            "命中空/UNKNOWN 保留词或占位符，fail-closed 拒绝放行。"
        )
    if model_info["ambiguous"]:
        raise SystemExit(
            f"[BLOCKED] 家族冲突拦阻：所选来源 {source_label!r} 的模型 {active_model!r} "
            f"同时命中多个冲突模型家族 {sorted(model_info['all_families'])}，fail-closed 拒绝放行。"
        )

    explicit_fb_fam = _validate_explicit_source_family(
        active_pf.get("family"), source_label, extra_families=extra_families
    )
    model_derived_fam: str | None = model_info["derived_family"]
    model_all_fams: set[str] = set(model_info["all_families"])

    if explicit_fb_fam is None and model_derived_fam is None:
        raise SystemExit(
            f"[BLOCKED] 未知家族拦阻：所选来源 {source_label!r} 的模型 {active_model!r} "
            "无法识别模型身份归属且未声明有效显式 family（UNKNOWN），fail-closed 拒绝跳过跨家族检查！"
        )

    if (
        explicit_fb_fam is not None
        and model_derived_fam is not None
        and explicit_fb_fam.casefold() != model_derived_fam.casefold()
    ):
        raise SystemExit(
            f"[BLOCKED] 家族冲突拦阻：所选来源 {source_label!r} 显式声明 family={explicit_fb_fam!r} "
            f"与模型 {active_model!r} 识别家族 {model_derived_fam!r} 冲突！"
        )

    if explicit_fb_fam is not None and explicit_fb_fam.casefold() != reviewer_fam.casefold():
        raise SystemExit(
            f"[BLOCKED] 家族不一致拦阻：所选来源 {source_label!r} 显式声明 family={explicit_fb_fam!r} "
            f"与复核助手 {chosen['id']} 声明家族 {reviewer_fam!r} 不一致！"
        )

    mismatched_model_fams = sorted(f for f in model_all_fams if f.casefold() != reviewer_fam.casefold())
    if mismatched_model_fams:
        raise SystemExit(
            f"[BLOCKED] 家族不一致拦阻：所选来源 {source_label!r} 的模型 {active_model!r} "
            f"命中家族 {mismatched_model_fams}，与复核助手 {chosen['id']} 声明家族 {reviewer_fam!r} 不一致！"
        )

    exec_fams_lower = {f.lower() for f in effective_exec_fams}
    involved_fams: set[str] = {reviewer_fam} | model_all_fams
    if explicit_fb_fam is not None:
        involved_fams.add(explicit_fb_fam)
    collisions = sorted(f for f in involved_fams if f.lower() in exec_fams_lower)
    if collisions:
        raise SystemExit(
            f"[BLOCKED] 家族互斥拦阻：所选来源 {source_label!r}（模型 {active_model!r}）涉及家族 "
            f"{sorted(involved_fams)}，与执行方家族集合 {sorted(effective_exec_fams)} 发生碰撞（{collisions}）！"
        )

    # Store ONLY validated clean normalized strings into active_pf for downstream delivery
    active_pf["source"] = source_label
    active_pf["model"] = active_model
    active_pf["agent"] = clean_agent
    active_pf["effort"] = clean_effort
    active_pf["route"] = clean_route
    active_pf["assistant"] = clean_assistant
    if explicit_fb_fam is not None:
        active_pf["family"] = explicit_fb_fam

    return active_pf, source_label, is_fallback, fallback_index


def _extract_progress_section_lines(text: str) -> list[str]:
    """Locate the unique visible `## 进度回写` / `### 进度回写` section and return its body lines."""
    # Unified lexical cleaning BEFORE heading counting, slicing, or field parsing
    try:
        visible_lines = _lex_markdown_lines(
            text,
            keep_fences=False,
            fail_on_comment_fence_ambiguity=True,
        )
    except _MarkdownCommentFenceAmbiguityError as exc:
        raise SystemExit(
            f"[BLOCKED] 任务卡 Markdown 存在跨代码围栏的 HTML 注释歧义（{exc}），为防止围栏伪造，拒绝触发独立复核。"
        )

    status_code, section_lines, heading_count, sec_level = _locate_unique_progress_section(visible_lines)
    if status_code == "missing":
        raise SystemExit("[BLOCKED] 任务卡缺少「## 进度回写」章节，拒绝触发复核。")
    if status_code == "duplicate":
        raise SystemExit(
            f"[BLOCKED] 任务卡存在 {heading_count} 个「进度回写」标题（含重复或嵌套同名标题），存在二义性，拒绝触发复核。"
        )
    if status_code == "invalid_level":
        raise SystemExit(
            f"[BLOCKED] 「进度回写」标题层级非法（level={sec_level}，仅允许 ## 或 ###），拒绝触发复核。"
        )
    return section_lines


def extract_progress_reviewer_rows(
    text: str,
    extra_families: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Extract all T1 multi-line reviewer entries (`- 复核方：`, `- 复核方（一审）：`, `- 复核方(R2)：`, etc.)."""
    section_lines = _extract_progress_section_lines(text)
    rows: list[dict[str, Any]] = []
    for raw_line in section_lines:
        m_rv = _REVIEWER_PROGRESS_LINE_RE.match(raw_line)
        if not m_rv:
            continue
        head = re.split(r"[：:]", raw_line, maxsplit=1)[0]
        label = re.sub(r"^[-*+][ \t]+", "", head).replace("*", "").strip() or "复核方"
        body = m_rv.group(1).strip(" \t")
        fams = sorted(detect_families(body, extra_families)) if body else []
        rows.append({
            "label": label,
            "text": body,
            "families": fams,
        })
    return rows


def extract_progress_section_fields(text: str) -> tuple[str, str]:
    """Strictly extract `- 状态：` and `- 执行方：` ONLY from the unique visible `## 进度回写` section.

    Hard-blocks on:
      - Fenced code block & HTML comment spoofing (unified FSM pre-pass `strip_fenced_and_html_comments`
        runs BEFORE heading counting, section slicing, and line-level field parsing)
      - Missing or duplicate/nested `进度回写` headings anywhere in visible Markdown (count != 1)
      - Cross-line continuation (`- 状态：\\n🟡待复核` or `- 执行方：\\n...` — strictly single-line `[ \\t]*`)
      - Missing, duplicate, or empty `- 状态：` / `- 执行方：` inside the section
      - Tolerates arbitrary T1 multi-line `- 复核方...：` rows cleanly without interfering with status/executor parsing
    """
    section_lines = _extract_progress_section_lines(text)

    # Pass 3: strict single-line scan (NEVER `\s*` across newlines!)
    status_matches: list[str] = []
    exec_matches: list[str] = []
    for raw_line in section_lines:
        if _REVIEWER_PROGRESS_LINE_RE.match(raw_line):
            continue
        m_st = re.match(r"^-[ \t]+\*{0,2}状态\*{0,2}[：:][ \t]*(.*)$", raw_line)
        if m_st:
            status_matches.append(m_st.group(1).strip(" \t"))
            continue
        m_ex = re.match(r"^-[ \t]+\*{0,2}执行方\*{0,2}[：:][ \t]*(.*)$", raw_line)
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
    *,
    after_commit: Callable[[Any], None] | None = None,
    on_error: Callable[[], None] | None = None,
) -> Any:
    """Serialize shared review ledger read-modify-write under an O_EXCL lock (<state_path>.lock).

    If ``after_commit`` is supplied, it runs while still holding ``<state_path>.lock`` right after
    the ledger write commits, so per-fp lock cleanup cannot race with a concurrent re-claim.
    If ``on_error`` is supplied and an exception occurs before commit finishes, it runs while still
    holding ``<state_path>.lock`` so newly created per-fp locks can be rolled back atomically.
    """
    lock_path = Path(f"{state_path}.lock")
    token = acquire_retry_excl_lock(lock_path, kind="review_ledger")
    try:
        try:
            state = load_state(state_path, strict=True)
            changed, result = mutator(state)
            if changed:
                atomic_write_json(state_path, state)
        except BaseException:
            if on_error is not None:
                try:
                    on_error()
                except Exception:
                    pass
            raise
        if after_commit is not None:
            after_commit(result)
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
    expected_client_ref: str | None = None,
    expected_lock_token: str | None = None,
    *,
    allow_legacy_tokenless: bool = False,
    legacy_owner_pid: int | None = None,
) -> bool:
    """Remove per-fp lock fail-closed only when ownership metadata matches this round.

    If the on-disk lock carries a per-round unique identity (``lock_token`` and/or ``client_ref``),
    removal requires exact matching proof from the caller; missing or mismatched proof preserves
    the lock. Tokenless legacy/crash locks are only removed when ``allow_legacy_tokenless=True``
    (called inside a serialized ledger transaction) and the lock's PID is either absent, dead, or
    matches ``legacy_owner_pid``.
    """
    if not lock_path.exists():
        return False
    try:
        raw_meta = json.loads(lock_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(raw_meta, dict):
        return False
    meta = raw_meta
    if expected_fp is not None and meta.get("fp") != expected_fp:
        return False
    if expected_pid is not None and meta.get("pid") != expected_pid:
        return False

    lock_tok = meta.get("lock_token")
    lock_cref = meta.get("client_ref")
    has_lock_tok = isinstance(lock_tok, str) and bool(lock_tok.strip())
    has_lock_cref = isinstance(lock_cref, str) and bool(lock_cref.strip())
    has_exp_tok = isinstance(expected_lock_token, str) and bool(expected_lock_token.strip())
    has_exp_cref = isinstance(expected_client_ref, str) and bool(expected_client_ref.strip())

    if has_lock_tok:
        if not has_exp_tok or lock_tok != expected_lock_token:
            return False
    if has_lock_cref:
        if not has_exp_cref or lock_cref != expected_client_ref:
            return False

    if not has_lock_tok and not has_lock_cref:
        if not allow_legacy_tokenless:
            return False
        meta_pid = meta.get("pid")
        if meta_pid is not None:
            pid_matches_owner = legacy_owner_pid is not None and meta_pid == legacy_owner_pid
            if not pid_matches_owner and is_pid_alive(meta_pid):
                return False

    return _unlink_with_retry(lock_path)


def release_lock_safely(
    lock_path: Path,
    expected_pid: int,
    expected_fp: str | None = None,
    expected_client_ref: str | None = None,
    expected_lock_token: str | None = None,
    *,
    state_path: Path | None = None,
) -> bool:
    """Release this round's per-fp lock safely.

    When ``state_path`` is provided, serializes under ``<state_path>.lock``, reloads the current
    ledger record for ``expected_fp``, and removes ``lock_path`` ONLY if the current ledger record
    still belongs to this round's ``(client_ref, lock_token)`` and the on-disk lock matches.
    """
    if state_path is not None:
        ledger_lock = Path(f"{state_path}.lock")
        token = None
        try:
            token = acquire_retry_excl_lock(ledger_lock, kind="review_ledger")
            latest_state, _err = _load_state_strict_for_reconcile(state_path)
            if latest_state is None:
                return False
            if expected_fp is not None:
                cur = latest_state.get("triggered", {}).get(expected_fp)
                if not isinstance(cur, dict):
                    return False
                if expected_client_ref is not None and cur.get("client_ref") != expected_client_ref:
                    return False
                if expected_lock_token is not None and cur.get("lock_token") != expected_lock_token:
                    return False
            return remove_lock_if_matches(
                lock_path,
                expected_fp=expected_fp,
                expected_pid=expected_pid,
                expected_client_ref=expected_client_ref,
                expected_lock_token=expected_lock_token,
                allow_legacy_tokenless=False,
            )
        except (OSError, SystemExit):
            return False
        finally:
            if token is not None:
                release_retry_excl_lock(ledger_lock, token)
    try:
        return remove_lock_if_matches(
            lock_path,
            expected_fp=expected_fp,
            expected_pid=expected_pid,
            expected_client_ref=expected_client_ref,
            expected_lock_token=expected_lock_token,
            allow_legacy_tokenless=False,
        )
    except OSError:
        return False


def _extract_caller_round_proof(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """Validate optional caller-supplied ``--client-ref`` / ``--lock-token`` round identity arguments."""
    raw_cref = getattr(args, "client_ref", None)
    req_cref: str | None = None
    if raw_cref is not None:
        s_cref = str(raw_cref).strip()
        if not s_cref:
            raise SystemExit("[ERROR] --client-ref 不能为空。")
        req_cref = s_cref

    raw_tok = getattr(args, "lock_token", None)
    req_tok: str | None = None
    if raw_tok is not None:
        s_tok = str(raw_tok).strip()
        if not s_tok:
            raise SystemExit("[ERROR] --lock-token 不能为空。")
        req_tok = s_tok

    return req_cref, req_tok


def _assert_round_ownership(
    rec: dict[str, Any],
    fp: str,
    action: str,
    req_cref: str | None,
    req_tok: str | None,
) -> None:
    """Fail-closed when caller-provided round identity does not match the current ledger record."""
    if req_cref is not None:
        cur_cref = rec.get("client_ref")
        if not isinstance(cur_cref, str) or cur_cref != req_cref:
            raise SystemExit(
                f"[BLOCKED] 轮次归属不匹配（fp={fp}，当前 client_ref={cur_cref!r}，"
                f"请求 client_ref={req_cref!r}），拒绝执行 {action}，已保留当前账本与锁原样。"
            )
    if req_tok is not None:
        cur_tok = rec.get("lock_token")
        if not isinstance(cur_tok, str) or cur_tok != req_tok:
            raise SystemExit(
                f"[BLOCKED] 轮次归属不匹配（fp={fp}，lock_token 不符），"
                f"拒绝执行 {action}，已保留当前账本与锁原样。"
            )


def build_reverify_guidance(prev_report_display: Path, prev_report_sha256: str) -> str:
    return (
        "【复验模式（--reverify｜零上下文独立新窗）】\n"
        f"- 前轮复核报告路径：{prev_report_display}（sha256前12位：{prev_report_sha256[:12]}）\n"
        "- 复验要求：请先以冷读方式独立核查最新交付物与实测证据，再对照上述前轮复核报告中的 `## 会出错` 逐项核验"
        "是否已彻底修复且未引入新回归；保持零历史上下文的客观盲评。\n"
        "- 写盘边界：仅输出本轮独立复核报告并按规矩回写卡面「进度回写」与 STATUS.md，严禁覆写前轮报告或跨会话写入。\n\n"
    )


def build_prompt_mode_text(
    ws: Path,
    card_path: Path,
    rel_card: str,
    card_id: str,
    exec_fams_label: str,
    chosen: dict[str, Any],
    review_prompt: str,
    *,
    client_ref: str | None = None,
    reverify_guidance: str = "",
) -> str:
    ref_prefix = f"[review_ref:{client_ref}]\n" if client_ref else ""
    header = (
        f"{ref_prefix}"
        f"任务卡路径：{card_path}\n"
        f"工作区：{ws}（相对路径：{rel_card}）\n"
        f"请作为【{card_id}】跨家族独立复核方（执行方家族：{exec_fams_label} → "
        f"复核方：{chosen['name']}/{chosen['family']}），严格按工作区 AGENTS.md、"
        f"协作规矩及卡面「独立复核提示词」执行零历史上下文的只读独立复核。\n\n"
        f"{reverify_guidance}"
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
    *,
    reverify_guidance: str = "",
) -> str:
    return (
        f"[review_ref:{client_ref}]\n"
        f"任务卡路径：{card_path}\n"
        f"工作区：{ws}（相对路径：{rel_card}）\n"
        f"请作为【{card_id}】跨家族独立复核方（执行方家族：{exec_fams_label} → "
        f"复核方：{chosen['name']}/{chosen['family']}），严格按工作区 AGENTS.md、"
        f"协作规矩及以下卡面「独立复核提示词」执行零历史上下文的只读独立复核。\n\n"
        f"{reverify_guidance}"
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
    aid = chosen.get("id", "unknown")
    fb_agent = _validate_clean_str_field(
        fb.get("agent"),
        f"复核助手 {aid} 的 prompt_fallback.agent",
        required=False,
        forbid_unknown=True,
        forbid_internal_whitespace=True,
    )
    fb_model = _validate_clean_str_field(
        fb.get("model"),
        f"复核助手 {aid} 的 prompt_fallback.model",
        required=False,
        forbid_unknown=True,
        forbid_internal_whitespace=True,
    )
    fb_effort = _validate_clean_str_field(
        fb.get("effort"), f"复核助手 {aid} 的 prompt_fallback.effort", required=False, forbid_unknown=False
    )
    fb_route = _validate_clean_str_field(
        fb.get("route"), f"复核助手 {aid} 的 prompt_fallback.route", required=False, forbid_unknown=False
    )
    fb_assistant = _validate_clean_str_field(
        fb.get("assistant"), f"复核助手 {aid} 的 prompt_fallback.assistant", required=False, forbid_unknown=True
    )
    fb_source = (
        _validate_clean_str_field(
            fb.get("source") or chosen.get("active_source") or chosen.get("source") or "primary",
            f"复核助手 {aid} 的 source",
            required=True,
            forbid_unknown=True,
        )
        or "primary"
    )
    has_use_assistant_key = "use_assistant" in fb
    fb_use_assistant = bool(fb.get("use_assistant", False))

    if not fb_agent and not fb_assistant:
        raise SystemExit(
            f"[BLOCKED] 复核助手 {aid} 缺少 prompt_fallback.agent 或 assistant 配置，"
            "无法构建 --mode mcp-lock 的 MCP 派审载荷。"
        )

    mcp_args: dict[str, Any] = {
        "sessionKey": None,
        "clientRef": client_ref,
        "workdir": str(ws),
    }
    if fb_agent:
        mcp_args["agent"] = fb_agent
    if fb_model:
        mcp_args["model"] = fb_model
    if fb_effort:
        mcp_args["effort"] = fb_effort
    if fb_route:
        mcp_args["route"] = fb_route
    if fb_assistant and (fb_use_assistant or not fb_agent or not has_use_assistant_key):
        mcp_args["assistant"] = fb_assistant
    if quiet_opt == "true":
        mcp_args["quiet"] = True
    elif quiet_opt == "false":
        mcp_args["quiet"] = False
    mcp_args["prompt"] = prompt_text

    target_meta = {
        "source": fb_source,
        "agent": fb_agent,
        "model": fb_model,
        "effort": fb_effort,
        "route": fb_route,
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
    aid = chosen.get("id", "unknown")
    agent = _validate_clean_str_field(
        fb.get("agent"),
        f"复核助手 {aid} 的 prompt_fallback.agent",
        required=False,
        forbid_unknown=True,
        forbid_internal_whitespace=True,
    )
    model = _validate_clean_str_field(
        fb.get("model"),
        f"复核助手 {aid} 的 prompt_fallback.model",
        required=False,
        forbid_unknown=True,
        forbid_internal_whitespace=True,
    )
    effort = _validate_clean_str_field(
        fb.get("effort"), f"复核助手 {aid} 的 prompt_fallback.effort", required=False, forbid_unknown=False
    )
    route = _validate_clean_str_field(
        fb.get("route"), f"复核助手 {aid} 的 prompt_fallback.route", required=False, forbid_unknown=False
    )
    assistant = _validate_clean_str_field(
        fb.get("assistant"), f"复核助手 {aid} 的 prompt_fallback.assistant", required=False, forbid_unknown=True
    )
    source = (
        _validate_clean_str_field(
            fb.get("source") or chosen.get("active_source") or chosen.get("source") or "primary",
            f"复核助手 {aid} 的 source",
            required=True,
            forbid_unknown=True,
        )
        or "primary"
    )
    has_use_assistant_key = "use_assistant" in fb
    use_assistant = bool(fb.get("use_assistant", False))
    pass_assistant = bool(assistant and (use_assistant or not agent or not has_use_assistant_key))

    if not agent and not assistant:
        return False, {
            "stage": "config",
            "stderr": f"助手 {aid} 缺少 prompt_fallback.agent 或 assistant 配置，无法降级新窗口 prompt。",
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
        cmd.extend(["--agent", agent])
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["--effort", effort])
    if route:
        cmd.extend(["--route", route])
    if pass_assistant and assistant:
        cmd.extend(["--assistant", assistant])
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
            "source": source,
            "agent": agent,
            "model": model,
            "effort": effort,
            "route": route,
            "assistant": assistant if pass_assistant else None,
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
    req_cref, req_tok = _extract_caller_round_proof(args)

    def _commit_tx(cur_state: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        triggered = cur_state.setdefault("triggered", {})
        rec = triggered.get(fp)
        if not isinstance(rec, dict):
            raise SystemExit(f"[ERROR] 复核账本中未找到 fp={fp}。")
        _assert_round_ownership(rec, fp, "--commit", req_cref, req_tok)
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

    lock_removed_box = [False]

    def _after_commit_lock(committed_rec: dict[str, Any]) -> None:
        lock_removed_box[0] = remove_lock_if_matches(
            locks_dir / f"review_{fp}.lock",
            expected_fp=fp,
            expected_client_ref=committed_rec.get("client_ref"),
            expected_lock_token=committed_rec.get("lock_token"),
            allow_legacy_tokenless=True,
            legacy_owner_pid=committed_rec.get("pid"),
        )

    rec = update_ledger_atomic(state_path, _commit_tx, after_commit=_after_commit_lock)
    lock_removed = lock_removed_box[0]

    print(json.dumps({
        "ok": True,
        "action": "COMMITTED",
        "fp": fp,
        "client_ref": rec.get("client_ref"),
        "sessionKey": rec["sessionKey"],
        "committed_at": rec["committed_at"],
        "lock_removed": lock_removed,
    }, ensure_ascii=False, indent=2))
    return 0


def _quote_cli_arg(val: str, *, shell: str | None = None) -> str:
    """Quote a CLI argument as a shell verbatim literal without variable or command expansion."""
    cleaned = re.sub(r"[\r\n\x00-\x1f\x7f]+", " ", val)
    eff_shell = (shell or ("powershell" if os.name == "nt" else "posix")).lower()
    if eff_shell == "powershell":
        if not cleaned:
            return "''"
        if re.fullmatch(r"[A-Za-z0-9._/\\:-]+", cleaned) and not cleaned.startswith("-"):
            return cleaned
        escaped = cleaned
        for q_ch in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
            escaped = escaped.replace(q_ch, q_ch + q_ch)
        return f"'{escaped}'"
    return shlex.quote(cleaned)


def _format_cli_command(argv: list[str], *, shell: str | None = None) -> str:
    parts: list[str] = []
    for idx, tok in enumerate(argv):
        if idx < 2 or (tok.startswith("--") and re.fullmatch(r"--[a-z0-9-]+", tok)):
            parts.append(tok)
        else:
            parts.append(_quote_cli_arg(tok, shell=shell))
    return " ".join(parts)


def build_suggested_recovery_entries(
    rec: dict[str, Any],
    args: argparse.Namespace,
) -> tuple[list[str], list[list[str]]]:
    """Build up to 2 sanitized reusable recovery commands + structured argv arrays (fail-safe; never raises)."""
    try:
        ws_raw = str(rec.get("workspace") or getattr(args, "workspace", None) or "").strip()
        card_raw = str(rec.get("card") or rec.get("card_id") or getattr(args, "card", None) or "").strip()
        if not ws_raw or not card_raw:
            return [], []

        cfg = load_config(getattr(args, "config", None))
        assistants = cfg.get("assistants") or {}
        if not isinstance(assistants, dict) or not assistants:
            return [], []

        raw_mode = str(
            rec.get("requested_mode")
            or rec.get("delivery_mode")
            or rec.get("mode")
            or "mcp-lock"
        ).strip().lower()
        if raw_mode not in ("auto", "chat", "prompt", "mcp-lock"):
            raw_mode = "mcp-lock"

        orig_token = str(rec.get("reviewer_id") or rec.get("reviewer") or "").strip()
        orig_id = norm_reviewer(orig_token, cfg) if orig_token else None
        chosen = assistants.get(orig_id) if orig_id else None

        try:
            ws_cf = load_workspace_custom_families(Path(ws_raw))
        except (Exception, SystemExit):
            ws_cf = {}
        eff_cf = merge_custom_families(cfg.get("custom_families") or {}, ws_cf)

        exec_fams_set: set[str] = set()
        exec_fams_lower: set[str] = set()
        raw_ef = rec.get("executor_families")
        if isinstance(raw_ef, list):
            for ef in raw_ef:
                if isinstance(ef, str) and ef.strip():
                    ef_clean = _nfkc_strip(ef)
                    if ef_clean and not _is_reserved_unknown(ef_clean):
                        exec_fams_set.add(ef_clean)
                        exec_fams_lower.add(ef_clean.lower())
        if not exec_fams_lower:
            try:
                card_p_str = str(rec.get("card_path") or "").strip()
                card_p = Path(card_p_str) if card_p_str else find_card(Path(ws_raw), card_raw)
                if card_p.is_file():
                    _, exec_line = extract_progress_section_fields(card_p.read_text(encoding="utf-8", errors="replace"))
                    for ef in detect_families(exec_line, eff_cf):
                        if ef and not _is_reserved_unknown(ef):
                            ef_clean = _nfkc_strip(ef)
                            exec_fams_set.add(ef_clean)
                            exec_fams_lower.add(ef_clean.lower())
            except (Exception, SystemExit):
                pass

        reverify_argv: list[str] = []
        if rec.get("reverify") and rec.get("prev_report"):
            prev_rep_str = str(rec["prev_report"])
            if prev_rep_str.startswith("-"):
                reverify_argv = ["--reverify", f"--prev-report={prev_rep_str}"]
            else:
                reverify_argv = ["--reverify", "--prev-report", prev_rep_str]

        reviewer_argv: list[str] = ["--reviewer", orig_id] if orig_id else []
        suggestions: list[str] = []
        suggestions_argv: list[list[str]] = []

        # 1. Next available & pre-verified fallback source for the original reviewer
        if isinstance(chosen, dict):
            fallbacks: list[dict[str, Any]] = list(chosen.get("fallbacks") or [])
            if fallbacks:
                cur_fb_idx = rec.get("fallback_index")
                cur_src = str(rec.get("source") or "").strip()
                fb_used = bool(rec.get("fallback_source_used"))

                primary_src_norm = ""
                for raw_p in ((chosen.get("prompt_fallback") or {}).get("source"), chosen.get("source")):
                    if isinstance(raw_p, str) and not _has_unicode_cf(raw_p):
                        s_p = _nfkc_strip(raw_p)
                        if s_p:
                            primary_src_norm = s_p
                            break
                primary_cmp = (primary_src_norm or "primary").lower()

                start_idx: int | None = None
                if isinstance(cur_fb_idx, int) and not isinstance(cur_fb_idx, bool) and cur_fb_idx >= 0:
                    start_idx = cur_fb_idx + 1
                elif fb_used and cur_src:
                    matched_idx = -1
                    for i, fb in enumerate(fallbacks):
                        fb_s = str(fb.get("source") or f"fallback-{i}").strip()
                        if fb_s.lower() == cur_src.lower():
                            matched_idx = i
                            break
                    start_idx = (matched_idx + 1) if matched_idx >= 0 else 0
                else:
                    matched_idx = -1
                    if cur_src and cur_src.lower() != primary_cmp:
                        for i, fb in enumerate(fallbacks):
                            fb_s = str(fb.get("source") or f"fallback-{i}").strip()
                            if fb_s.lower() == cur_src.lower():
                                matched_idx = i
                                break
                    start_idx = (matched_idx + 1) if matched_idx >= 0 else 0

                if start_idx is not None:
                    for cand_idx in range(start_idx, len(fallbacks)):
                        cand_fb = fallbacks[cand_idx]
                        if not isinstance(cand_fb, dict):
                            continue
                        earlier_names = {
                            _nfkc_strip(fb_j["source"]).lower()
                            for fb_j in fallbacks[:cand_idx]
                            if isinstance(fb_j, dict)
                            and isinstance(fb_j.get("source"), str)
                            and not _has_unicode_cf(fb_j["source"])
                            and _nfkc_strip(fb_j["source"])
                        }
                        raw_src = cand_fb.get("source")
                        clean_src = ""
                        if isinstance(raw_src, str) and not _has_unicode_cf(raw_src):
                            if not any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_src):
                                clean_src = _nfkc_strip(raw_src)
                        is_ambiguous = (
                            not clean_src
                            or clean_src.lower() in ("primary", "next", "unknown")
                            or bool(re.fullmatch(r"-?\d+", clean_src))
                            or clean_src.startswith("-")
                            or (bool(primary_src_norm) and clean_src.lower() == primary_src_norm.lower())
                            or (clean_src.lower() in earlier_names)
                        )
                        cand_tokens = [str(cand_idx)] if is_ambiguous else [clean_src, str(cand_idx)]
                        verified_tok: str | None = None
                        for tok in cand_tokens:
                            try:
                                _pf, _src, _is_fb, _fb_i = resolve_delivery_source(
                                    chosen, tok, exec_fams_set, extra_families=eff_cf
                                )
                                if _is_fb and _fb_i == cand_idx:
                                    verified_tok = tok
                                    break
                            except (Exception, SystemExit):
                                continue
                        if verified_tok is not None:
                            fb_mode = "prompt" if raw_mode == "chat" else raw_mode
                            argv = [
                                "python",
                                "trigger_review.py",
                                "--workspace",
                                ws_raw,
                                "--card",
                                card_raw,
                                "--mode",
                                fb_mode,
                                *reviewer_argv,
                                "--fallback-source",
                                verified_tok,
                                *reverify_argv,
                            ]
                            suggestions_argv.append(argv)
                            suggestions.append(_format_cli_command(argv))
                            break

        # 2. Next eligible cross-family reviewer
        orig_fam = ""
        if isinstance(chosen, dict):
            orig_fam = _nfkc_strip(str(chosen.get("family") or ""))
        if not orig_fam:
            orig_fam = _nfkc_strip(str(rec.get("reviewer_family") or ""))
        orig_fam_lower = orig_fam.lower() if orig_fam and not _is_reserved_unknown(orig_fam) else ""

        seen_ids: set[str] = set()
        ordered_ids: list[str] = []
        for aid in list(cfg.get("code_order") or []) + list(cfg.get("prose_order") or []) + list(assistants.keys()):
            if aid in assistants and aid not in seen_ids:
                seen_ids.add(aid)
                ordered_ids.append(aid)

        has_alt_reviewer = False
        for aid in ordered_ids:
            if orig_id and aid == orig_id:
                continue
            cand = assistants[aid]
            cand_fam = _nfkc_strip(str(cand.get("family") or ""))
            if not cand_fam or _is_reserved_unknown(cand_fam):
                continue
            cand_fam_lower = cand_fam.lower()
            if orig_fam_lower and cand_fam_lower == orig_fam_lower:
                continue
            if cand_fam_lower in exec_fams_lower:
                continue
            has_alt_reviewer = True
            break

        if has_alt_reviewer:
            next_mode = "prompt" if (raw_mode == "chat" and reverify_argv) else raw_mode
            argv = [
                "python",
                "trigger_review.py",
                "--workspace",
                ws_raw,
                "--card",
                card_raw,
                "--mode",
                next_mode,
                *reviewer_argv,
                "--next-reviewer",
                *reverify_argv,
            ]
            suggestions_argv.append(argv)
            suggestions.append(_format_cli_command(argv))

        return suggestions[:2], suggestions_argv[:2]
    except (Exception, SystemExit):
        return [], []


def build_suggested_recovery(rec: dict[str, Any], args: argparse.Namespace) -> list[str]:
    """Build up to 2 sanitized reusable recovery commands for --void / --fail (fail-safe; never raises)."""
    cmds, _ = build_suggested_recovery_entries(rec, args)
    return cmds


def handle_fail(args: argparse.Namespace, state_path: Path, locks_dir: Path) -> int:
    if not args.fp:
        raise SystemExit("[ERROR] --fail 需要 --fp 参数。")
    fp = args.fp.strip()
    err_msg = (args.error or "marked failed by caller").strip()
    req_cref, req_tok = _extract_caller_round_proof(args)

    def _fail_tx(cur_state: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        triggered = cur_state.setdefault("triggered", {})
        rec = triggered.get(fp)
        if not isinstance(rec, dict):
            raise SystemExit(f"[ERROR] 复核账本中未找到 fp={fp}。")
        _assert_round_ownership(rec, fp, "--fail", req_cref, req_tok)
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

    lock_removed_box = [False]

    def _after_fail_lock(failed_rec: dict[str, Any]) -> None:
        lock_removed_box[0] = remove_lock_if_matches(
            locks_dir / f"review_{fp}.lock",
            expected_fp=fp,
            expected_client_ref=failed_rec.get("client_ref"),
            expected_lock_token=failed_rec.get("lock_token"),
            allow_legacy_tokenless=True,
            legacy_owner_pid=failed_rec.get("pid"),
        )

    rec = update_ledger_atomic(state_path, _fail_tx, after_commit=_after_fail_lock)
    lock_removed = lock_removed_box[0]
    sugs, sugs_argv = build_suggested_recovery_entries(rec, args)

    print(json.dumps({
        "ok": True,
        "action": "MARKED_FAILURE",
        "fp": fp,
        "client_ref": rec.get("client_ref"),
        "error": rec["error"],
        "failed_at": rec["failed_at"],
        "lock_removed": lock_removed,
        "suggested_recovery": sugs,
        "suggested_recovery_argv": sugs_argv,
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
    rec_ws_canon_raw = str(rec.get("workspace_canonical") or "").strip()
    ws_norms: set[str] = set()
    if rec_ws_raw:
        ws_norms.add(os.path.normcase(os.path.normpath(rec_ws_raw)))
        ws_norms.add(norm_canonical_path(rec_ws_raw))
    if rec_ws_canon_raw:
        ws_norms.add(os.path.normcase(os.path.normpath(rec_ws_canon_raw)))
        ws_norms.add(norm_canonical_path(rec_ws_canon_raw))
    ws_norms.discard("")
    rec_agent = str(rec.get("agent") or "").strip().lower()
    started_dt = parse_iso(rec.get("started_at")) or parse_iso(rec.get("ts"))

    def _workdir_and_agent_ok(sess: dict[str, Any]) -> bool:
        if ws_norms:
            s_ws_raw = str(sess.get("workdir") or "").strip()
            if not s_ws_raw:
                return False
            s_norms = {
                os.path.normcase(os.path.normpath(s_ws_raw)),
                norm_canonical_path(s_ws_raw),
            }
            if not (s_norms & ws_norms):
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
        orig_rec_cref = rec.get("client_ref")
        orig_rec_tok = rec.get("lock_token")
        orig_rec_started = rec.get("started_at")
        if matched_key:
            def _apply_reconcile_ok(cur_state: dict[str, Any]) -> tuple[bool, dict[str, Any] | None]:
                cur = cur_state.setdefault("triggered", {}).get(fp)
                if not isinstance(cur, dict) or cur.get("status", "success") != "pending":
                    return False, None
                if (
                    cur.get("client_ref") != orig_rec_cref
                    or cur.get("lock_token") != orig_rec_tok
                    or cur.get("started_at") != orig_rec_started
                ):
                    return False, None
                cur["status"] = "success"
                cur["delivery_mode"] = cur.get("delivery_mode") or cur.get("mode") or "mcp-lock"
                cur["sessionKey"] = matched_key
                cur["reconciled_at"] = reconciled_at
                cur["reconcile_outcome"] = "matched_live_session"
                cur["ts"] = reconciled_at
                return True, dict(cur)

            def _after_reconcile_ok(applied_rec: dict[str, Any] | None) -> None:
                if applied_rec is not None:
                    remove_lock_if_matches(
                        lock_path,
                        expected_fp=fp,
                        expected_client_ref=applied_rec.get("client_ref"),
                        expected_lock_token=applied_rec.get("lock_token"),
                        allow_legacy_tokenless=True,
                        legacy_owner_pid=applied_rec.get("pid"),
                    )

            applied_rec = update_ledger_atomic(state_path, _apply_reconcile_ok, after_commit=_after_reconcile_ok)
            if applied_rec is not None:
                results.append({
                    "fp": fp,
                    "outcome": "reconciled_success",
                    "sessionKey": matched_key,
                })
        else:
            def _apply_reconcile_fail(cur_state: dict[str, Any]) -> tuple[bool, dict[str, Any] | None]:
                cur = cur_state.setdefault("triggered", {}).get(fp)
                if not isinstance(cur, dict) or cur.get("status", "success") != "pending":
                    return False, None
                if (
                    cur.get("client_ref") != orig_rec_cref
                    or cur.get("lock_token") != orig_rec_tok
                    or cur.get("started_at") != orig_rec_started
                ):
                    return False, None
                cur["status"] = "failure"
                cur["error_code"] = "reconciled_no_session"
                cur["error"] = "reconciled_no_session"
                cur["error_msg"] = "reconciled against live sessions: no matching session created"
                cur["reconciled_at"] = reconciled_at
                cur["reconcile_outcome"] = "no_live_session"
                return True, dict(cur)

            def _after_reconcile_fail(applied_rec: dict[str, Any] | None) -> None:
                if applied_rec is not None:
                    remove_lock_if_matches(
                        lock_path,
                        expected_fp=fp,
                        expected_client_ref=applied_rec.get("client_ref"),
                        expected_lock_token=applied_rec.get("lock_token"),
                        allow_legacy_tokenless=True,
                        legacy_owner_pid=applied_rec.get("pid"),
                    )

            applied_rec = update_ledger_atomic(state_path, _apply_reconcile_fail, after_commit=_after_reconcile_fail)
            if applied_rec is not None:
                results.append({
                    "fp": fp,
                    "outcome": "reconciled_failure",
                    "error_code": "reconciled_no_session",
                })

    # Part 2: Orphan-lock recovery for review_*.lock only, serialized under <state_path>.lock
    # so ledger reload, lock-file inspection, and orphan unlink cannot race with a concurrent re-claim.
    ledger_missing_indeterminate = False
    ledger_lock_path = Path(f"{state_path}.lock")
    part2_lock_token = acquire_retry_excl_lock(ledger_lock_path, kind="review_ledger")
    try:
        now_part2 = utc_now()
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
                        l_started = now_part2
                age_sec = (now_part2 - l_started).total_seconds()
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
                    hold_expired = (age_sec > eff_hold_ttl) or (hold_exp_dt is not None and now_part2 > hold_exp_dt)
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
                    if _unlink_with_retry(lf):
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
                    continue

                if is_terminal_rec or (not alive) or (age_sec > lease_sec) or args.force_reconcile:
                    if _unlink_with_retry(lf):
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
                else:
                    orphan_skipped_active.append({
                        "file": lf.name,
                        "fp": l_fp,
                        "pid": l_pid,
                        "age_seconds": round(age_sec, 1),
                    })
    finally:
        release_retry_excl_lock(ledger_lock_path, part2_lock_token)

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
    req_cref, req_tok = _extract_caller_round_proof(args)

    def _void_tx(cur_state: dict[str, Any]) -> tuple[bool, tuple[bool, dict[str, Any]]]:
        triggered = cur_state.setdefault("triggered", {})
        rec = triggered.get(fp)
        if not isinstance(rec, dict):
            raise SystemExit(f"[ERROR] 复核账本中未找到 fp={fp}。")
        _assert_round_ownership(rec, fp, "--void", req_cref, req_tok)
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

    removed_locks: list[str] = []
    lock_path = locks_dir / f"review_{fp}.lock"

    def _after_void_lock(tx_res: tuple[bool, dict[str, Any]]) -> None:
        _already, voided_rec = tx_res
        if remove_lock_if_matches(
            lock_path,
            expected_fp=fp,
            expected_client_ref=voided_rec.get("client_ref"),
            expected_lock_token=voided_rec.get("lock_token"),
            allow_legacy_tokenless=True,
            legacy_owner_pid=voided_rec.get("pid"),
        ):
            removed_locks.append(lock_path.name)

    already_voided, rec = update_ledger_atomic(state_path, _void_tx, after_commit=_after_void_lock)

    suggested_recovery, suggested_recovery_argv = build_suggested_recovery_entries(rec, args)

    if already_voided:
        print(json.dumps({
            "ok": True,
            "action": "ALREADY_VOIDED",
            "fp": fp,
            "client_ref": rec.get("client_ref"),
            "lock_removed": bool(removed_locks),
            "removed_locks": removed_locks,
            "record": rec,
            "suggested_recovery": suggested_recovery,
            "suggested_recovery_argv": suggested_recovery_argv,
        }, ensure_ascii=False, indent=2))
        return 0

    print(json.dumps({
        "ok": True,
        "action": "VOIDED",
        "fp": fp,
        "client_ref": rec.get("client_ref"),
        "void_reason": reason,
        "lock_removed": bool(removed_locks),
        "removed_locks": removed_locks,
        "suggested_recovery": suggested_recovery,
        "suggested_recovery_argv": suggested_recovery_argv,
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
    ap.add_argument(
        "--next-reviewer",
        action="store_true",
        help="Skip the default/card-pinned reviewer and pick the next cross-family eligible reviewer.",
    )
    ap.add_argument(
        "--exclude-reviewer",
        action="append",
        default=[],
        help="Exclude one or more reviewers (id/name/alias; repeatable or comma-separated).",
    )
    ap.add_argument(
        "--fallback-source",
        nargs="?",
        const="next",
        default=None,
        help=(
            "Switch delivery source from chosen assistant's `fallbacks`: omit for primary, "
            "flag alone or 'next' for fallbacks[0], 0-based index ('0', '1', ...), "
            "or provider name (case-insensitive) / 'primary'."
        ),
    )
    ap.add_argument(
        "--reverify",
        action="store_true",
        help="Dispatch a zero-context fresh-window re-verification review (requires --prev-report).",
    )
    ap.add_argument(
        "--prev-report",
        default=None,
        help="Path to the previous round review report (required with --reverify).",
    )
    ap.add_argument(
        "--expand-unc",
        action="store_true",
        help="Expand Windows mapped drive paths to UNC in external workdir and prompt text (default: preserve drive letter).",
    )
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
    ap.add_argument(
        "--client-ref",
        default=None,
        help="Optional per-round client_ref ownership proof (for --commit/--fail/--void).",
    )
    ap.add_argument(
        "--lock-token",
        default=None,
        help="Optional per-round lock_token ownership proof (for --commit/--fail/--void).",
    )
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

    if args.reverify and not args.prev_report:
        raise SystemExit("[BLOCKED] --reverify 必须同时指定 --prev-report <前轮复核报告路径>。")
    if args.prev_report and not args.reverify:
        raise SystemExit("[ERROR] --prev-report 仅可与 --reverify 联合使用。")

    cfg = load_config(args.config)
    port = args.port if args.port is not None else cfg["default_port"]
    room = args.room if args.room is not None else cfg["default_room"]

    ws = display_path(args.workspace, expand_unc=args.expand_unc)
    ws_canonical = canonical_path(ws)
    if not ws.is_dir():
        raise SystemExit(f"[ERROR] 工作区目录不存在：{ws}")

    ws_custom_families = load_workspace_custom_families(ws)
    effective_custom_families = merge_custom_families(cfg["custom_families"], ws_custom_families)

    card_path = find_card(ws, args.card, expand_unc=args.expand_unc)
    card_canonical = canonical_path(card_path)
    text = card_path.read_text(encoding="utf-8", errors="replace")

    prev_report_display: Path | None = None
    prev_report_canonical: str | None = None
    prev_report_sha256: str | None = None
    reverify_guidance = ""
    if args.reverify:
        raw_pr = Path(args.prev_report).expanduser()
        cand_pr = raw_pr if raw_pr.is_absolute() else (ws / raw_pr)
        if not cand_pr.is_file() and not raw_pr.is_absolute() and raw_pr.is_file():
            cand_pr = raw_pr
        prev_report_display = display_path(cand_pr, expand_unc=args.expand_unc)
        prev_report_canonical = canonical_path(prev_report_display)
        if not prev_report_display.is_file():
            raise SystemExit(f"[BLOCKED] --prev-report 文件不存在或不可读：{prev_report_display}")
        try:
            prev_bytes = prev_report_display.read_bytes()
        except OSError as exc:
            raise SystemExit(f"[BLOCKED] 读取 --prev-report 失败（{prev_report_display}）：{exc}") from exc
        prev_report_sha256 = hashlib.sha256(prev_bytes).hexdigest()
        reverify_guidance = build_reverify_guidance(prev_report_display, prev_report_sha256)

    # Gate 1: strictly parse `## 进度回写` (skipping fenced code blocks); status must strictly be 🟡待复核
    status, exec_line = extract_progress_section_fields(text)
    existing_reviewer_rows = extract_progress_reviewer_rows(text, effective_custom_families)
    if not is_pending_review_status(status):
        raise SystemExit(f"[BLOCKED] 任务卡「## 进度回写」当前状态为 {status!r}，不是「🟡待复核」，拒绝触发复核。")

    # Gate 2: multi-family extraction + snapshot superset + UNKNOWN hard block
    declared_exec_fams = detect_families(exec_line, effective_custom_families)
    if not declared_exec_fams or "UNKNOWN" in declared_exec_fams:
        raise SystemExit(
            f"[BLOCKED] 执行方模型家族缺失或含 UNKNOWN（解析结果={sorted(declared_exec_fams)}），"
            "默认路径硬阻断，请先在卡面执行方行补齐规范家族名。"
        )

    evidence_fams, snapshot_info = verify_snapshot_evidence(
        ws, card_path, exec_line, declared_exec_fams, effective_custom_families
    )
    effective_exec_fams = declared_exec_fams | evidence_fams
    if not effective_exec_fams or "UNKNOWN" in effective_exec_fams:
        raise SystemExit(
            f"[BLOCKED] 有效执行方家族集合非法（{sorted(effective_exec_fams)}），硬阻断触发。"
        )
    exec_fams_label = "+".join(sorted(effective_exec_fams))

    try:
        visible_text = "\n".join(
            _lex_markdown_lines(
                text,
                keep_fences=False,
                fail_on_comment_fence_ambiguity=True,
            )
        )
    except _MarkdownCommentFenceAmbiguityError as exc:
        raise SystemExit(
            f"[BLOCKED] 任务卡 Markdown 存在跨代码围栏的 HTML 注释歧义（{exc}），为防止围栏伪造，拒绝触发独立复核。"
        )
    m_prod = re.search(r"^>[ \t]*产物类型[：:][ \t]*([^\r\n]+)", visible_text, flags=re.MULTILINE)
    product_type = m_prod.group(1).strip() if m_prod else ""

    m_override = re.search(r"^>[ \t]*指定复核助手[：:][ \t]*([^\r\n]+)", visible_text, flags=re.MULTILINE)
    card_override = m_override.group(1).strip() if m_override else None

    # Gate 3: review prompt must exist
    review_prompt = extract_review_prompt(text)
    if not review_prompt:
        raise SystemExit(f"[BLOCKED] 任务卡 {card_path.name} 未包含「## 📋 独立复核...提示词」段落，不自动触发。")

    # Gate 4: reviewer selection, source switching & set-based family mutual exclusion
    chosen_raw, reason = choose_reviewer(
        args.reviewer,
        card_override,
        product_type,
        effective_exec_fams,
        cfg,
        next_reviewer=args.next_reviewer,
        exclude_reviewers=args.exclude_reviewer,
    )
    active_pf, active_source, is_fallback_source, fallback_index = resolve_delivery_source(
        chosen_raw,
        args.fallback_source,
        effective_exec_fams,
        effective_custom_families,
    )
    chosen = dict(chosen_raw)
    chosen["prompt_fallback"] = active_pf
    chosen["active_source"] = active_source

    # Delivery mode routing guard: chat mode cannot bind fallback source/model or guarantee a fresh reverify window
    bound_window_reasons: list[str] = []
    if is_fallback_source or args.fallback_source is not None:
        bound_window_reasons.append(f"--fallback-source({active_source})")
    if args.reverify:
        bound_window_reasons.append("--reverify")

    effective_delivery_mode = args.mode
    auto_routed_to_prompt = False
    if bound_window_reasons:
        if args.mode == "chat":
            raise SystemExit(
                f"[BLOCKED] CHAT_MODE_UNSUPPORTED：当前启用了 {' 与 '.join(bound_window_reasons)}，"
                "Mode A（--mode chat）仅在频道线程 @助手，无法向宿主绑定备用来源/模型参数或保证零上下文独立新窗；"
                "请改用 --mode prompt 或 --mode mcp-lock（或使用默认 --mode auto 自动路由至 prompt）。"
            )
        if args.mode == "auto":
            effective_delivery_mode = "prompt"
            auto_routed_to_prompt = True

    active_use_assistant = bool(active_pf.get("use_assistant", False))
    active_has_ua_key = "use_assistant" in active_pf
    active_assistant = (
        str(active_pf["assistant"])
        if active_pf.get("assistant")
        and (active_use_assistant or not active_pf.get("agent") or not active_has_ua_key)
        else None
    )
    active_target_meta = {
        "source": active_source,
        "agent": str(active_pf["agent"]) if active_pf.get("agent") else None,
        "model": str(active_pf["model"]) if active_pf.get("model") else None,
        "effort": str(active_pf["effort"]) if active_pf.get("effort") else None,
        "route": str(active_pf["route"]) if active_pf.get("route") else None,
        "assistant": active_assistant,
    }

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
    fp_parts = [f"{card_canonical}|{exec_line}|{chosen['id']}"]
    if is_fallback_source:
        fp_parts.append(
            f"source={active_source}|fb_idx={fallback_index}|model={active_pf.get('model') or ''}"
        )
    if args.reverify and prev_report_canonical is not None and prev_report_sha256 is not None:
        fp_parts.append(
            f"reverify=1|prev_report={prev_report_canonical}|prev_sha={prev_report_sha256}"
        )
    fp = hashlib.sha256("|".join(fp_parts).encode("utf-8")).hexdigest()[:16]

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

    try:
        rel_card = card_path.relative_to(ws).as_posix()
    except ValueError:
        try:
            rel_card = Path(card_canonical).relative_to(Path(ws_canonical)).as_posix()
        except ValueError:
            rel_card = card_path.name

    use_thread = not args.flat
    is_mcp_lock = effective_delivery_mode == "mcp-lock"
    hold_ttl_sec = max(0, int(args.hold_ttl))
    client_ref = f"review-{args.card}-{fp[:8]}-{secrets.token_hex(4)}"

    root_message = (
        f"【跨家族独立复核{'（复验）' if args.reverify else ''}】{ws.name} / {args.card}（{card_path.stem}）\n"
        f"工作区：{ws}\n"
        f"执行方家族：{exec_fams_label} → 复核方：{chosen['name']}（{chosen['family']}）｜详情见回复线程"
    )
    chat_message = (
        f"@{chosen['name']} 自动触发跨家族独立复核（工作区：{ws}；任务卡：{rel_card}；"
        f"执行方家族：{exec_fams_label} → 复核方：{chosen['name']}/{chosen['family']}）。\n\n"
        f"{reverify_guidance}"
        f"请严格按以下卡面「独立复核提示词」与目标工作区 AGENTS.md / 协作规矩执行：\n\n"
        f"{review_prompt}"
    )
    prompt_message = build_prompt_mode_text(
        ws,
        card_path,
        rel_card,
        args.card,
        exec_fams_label,
        chosen,
        review_prompt,
        client_ref=client_ref,
        reverify_guidance=reverify_guidance,
    )

    mcp_args: dict[str, Any] | None = None
    mcp_target_meta: dict[str, Any] = active_target_meta
    if is_mcp_lock:
        mcp_prompt_text = build_mcp_review_prompt(
            ws,
            card_path,
            rel_card,
            args.card,
            exec_fams_label,
            chosen,
            review_prompt,
            client_ref,
            reverify_guidance=reverify_guidance,
        )
        mcp_args, mcp_target_meta = build_mcp_prompt_args(
            ws, chosen, client_ref, mcp_prompt_text, args.quiet
        )

    summary: dict[str, Any] = {
        "ok": True,
        "mode": "dry-run" if args.dry_run else ("mcp-lock" if is_mcp_lock else "dispatch"),
        "requested_delivery_mode": args.mode,
        "effective_delivery_mode": effective_delivery_mode,
        "auto_routed_to_prompt": auto_routed_to_prompt,
        "auto_route_reason": bound_window_reasons if auto_routed_to_prompt else [],
        "thread_isolated": use_thread,
        "workspace": str(ws),
        "workspace_canonical": ws_canonical,
        "card": str(card_path),
        "card_canonical": card_canonical,
        "status": status,
        "executor_family": exec_fams_label,
        "declared_exec_families": sorted(declared_exec_fams),
        "evidence_families": sorted(evidence_fams),
        "effective_exec_families": sorted(effective_exec_fams),
        "existing_reviewer_rows": existing_reviewer_rows,
        "snapshot": snapshot_info,
        "reviewer": chosen,
        "source": active_source,
        "fallback_source_used": is_fallback_source,
        "fallback_index": fallback_index,
        "reverify": bool(args.reverify),
        "prev_report": str(prev_report_display) if prev_report_display else None,
        "prev_report_canonical": prev_report_canonical,
        "prev_report_sha256": prev_report_sha256,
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
        if effective_delivery_mode in ("auto", "chat"):
            if use_thread:
                summary["root_message_preview"] = root_message
            summary["message_preview"] = chat_message
        if effective_delivery_mode in ("auto", "prompt"):
            summary["client_ref_preview"] = client_ref
            summary["prompt_fallback_preview"] = prompt_message
            summary["prompt_fallback_target"] = active_target_meta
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
    lock_token = secrets.token_hex(12)
    started_dt = utc_now()
    started_at = started_dt.isoformat()
    hold_expires_at = (
        (started_dt + timedelta(seconds=hold_ttl_sec)).isoformat() if is_mcp_lock else None
    )

    lock_payload: dict[str, Any] = {
        "kind": "review",
        "fp": fp,
        "pid": pid,
        "lock_token": lock_token,
        "workspace": str(ws),
        "workspace_canonical": ws_canonical,
        "card": args.card,
        "card_path": str(card_path),
        "card_canonical": card_canonical,
        "reviewer": chosen["id"],
        "reviewer_id": chosen["id"],
        "reviewer_family": chosen["family"],
        "source": active_source,
        "reverify": bool(args.reverify),
        "mode": effective_delivery_mode,
        "detached_hold": is_mcp_lock,
        "client_ref": client_ref,
        "started_at": started_at,
    }
    if is_mcp_lock:
        lock_payload["hold_ttl_sec"] = hold_ttl_sec
        lock_payload["hold_expires_at"] = hold_expires_at

    lock_acquired = False
    keep_lock_for_mcp = False
    try:
        pending_record: dict[str, Any] = {
            "ts": started_at,
            "started_at": started_at,
            "status": "pending",
            "workspace": str(ws),
            "workspace_canonical": ws_canonical,
            "card": args.card,
            "card_path": str(card_path),
            "card_canonical": card_canonical,
            "reviewer": chosen["id"],
            "reviewer_id": chosen["id"],
            "reviewer_name": chosen["name"],
            "reviewer_family": chosen["family"],
            "source": active_source,
            "fallback_source_used": is_fallback_source,
            "fallback_index": fallback_index,
            "reverify": bool(args.reverify),
            "prev_report": str(prev_report_display) if prev_report_display else None,
            "prev_report_sha256": prev_report_sha256,
            "executor_families": sorted(effective_exec_fams),
            "requested_mode": args.mode,
            "mode": effective_delivery_mode,
            "detached_hold": is_mcp_lock,
            "client_ref": client_ref,
            "lock_token": lock_token,
            "pid": pid,
            "sessionKey": None,
        }
        if is_mcp_lock or effective_delivery_mode in ("prompt", "auto"):
            target_for_rec = mcp_target_meta if is_mcp_lock else active_target_meta
            pending_record["agent"] = target_for_rec.get("agent")
            pending_record["model"] = target_for_rec.get("model")
            pending_record["effort"] = target_for_rec.get("effort")
            pending_record["route"] = target_for_rec.get("route")
            pending_record["assistant"] = target_for_rec.get("assistant")
        if is_mcp_lock:
            pending_record["hold_ttl_sec"] = hold_ttl_sec
            pending_record["hold_expires_at"] = hold_expires_at

        def _claim_pending(cur_state: dict[str, Any]) -> tuple[bool, tuple[str | None, dict[str, Any] | None]]:
            nonlocal lock_acquired
            triggered = cur_state.setdefault("triggered", {})
            prev_rec = triggered.get(fp)
            if isinstance(prev_rec, dict):
                prev_st = prev_rec.get("status", "success")
                # `pending` is unconditionally blocked even with --force (must resolve via --commit/--fail/--reconcile/--void)
                if prev_st == "pending":
                    return False, ("ALREADY_PENDING", prev_rec)
                if prev_st == "success" and not args.force:
                    return False, ("ALREADY_TRIGGERED", prev_rec)

            # Acquire per-fp lock INSIDE the ledger transaction lock so claim and --fail/--void/--commit cannot race.
            acquire_excl_lock(lock_path, lock_payload)
            lock_acquired = True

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

        def _rollback_claim_lock() -> None:
            nonlocal lock_acquired
            if lock_acquired:
                remove_lock_if_matches(
                    lock_path,
                    expected_fp=fp,
                    expected_pid=pid,
                    expected_client_ref=client_ref,
                    expected_lock_token=lock_token,
                    allow_legacy_tokenless=False,
                )
                lock_acquired = False

        early_action, existing_prev = update_ledger_atomic(
            state_path, _claim_pending, on_error=_rollback_claim_lock
        )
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
                "lock_token": lock_token,
                "lock_file": str(lock_path),
                "detached_hold": True,
                "hold_ttl_sec": hold_ttl_sec,
                "hold_expires_at": hold_expires_at,
                "prompt_fallback_target": mcp_target_meta,
                "mcp_payload": {
                    "action": "call",
                    "atom": "prompt",
                    "args": mcp_args,
                },
                "commit_hint": (
                    f"trigger_review.py --commit --fp {fp} --client-ref {client_ref} "
                    f"--lock-token {lock_token} --session-key <KEY>"
                ),
                "fail_hint": (
                    f"trigger_review.py --fail --fp {fp} --client-ref {client_ref} "
                    f"--lock-token {lock_token} --error \"<REASON>\""
                ),
            })
            print(json.dumps(mcp_out, ensure_ascii=False, indent=2))
            return 0

        def _persist_failure(delivery_mode: str, err_detail: Any, fb_from: str | None = None) -> None:
            fail_ts = utc_now_iso()

            def _apply_fail(cur_state: dict[str, Any]) -> tuple[bool, bool]:
                entry = cur_state.setdefault("triggered", {}).get(fp)
                if (
                    not isinstance(entry, dict)
                    or entry.get("status", "success") != "pending"
                    or entry.get("client_ref") != client_ref
                    or entry.get("lock_token") != lock_token
                ):
                    return False, False
                entry.update({
                    "status": "failure",
                    "delivery_mode": delivery_mode,
                    "error": err_detail,
                    "failed_at": fail_ts,
                })
                if fb_from:
                    entry["fallback_from"] = fb_from
                return True, True

            def _after_persist_fail(owned: bool) -> None:
                nonlocal lock_acquired
                if owned:
                    remove_lock_if_matches(
                        lock_path,
                        expected_fp=fp,
                        expected_pid=pid,
                        expected_client_ref=client_ref,
                        expected_lock_token=lock_token,
                        allow_legacy_tokenless=False,
                    )
                    lock_acquired = False

            update_ledger_atomic(state_path, _apply_fail, after_commit=_after_persist_fail)

        assert mirasim_cmd is not None
        actual_mode = effective_delivery_mode
        fallback_from = None
        delivery_info: dict[str, Any] = {}

        if effective_delivery_mode in ("auto", "chat"):
            ok, chat_res = dispatch_via_chat(
                mirasim_cmd, port, room, use_thread, root_message, chat_message, chosen
            )
            if ok:
                actual_mode = "chat"
                delivery_info = chat_res
            elif effective_delivery_mode == "auto" and chat_res.get("unavailable"):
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
            "workspace_canonical": ws_canonical,
            "card": args.card,
            "card_path": str(card_path),
            "card_canonical": card_canonical,
            "reviewer": chosen["id"],
            "reviewer_id": chosen["id"],
            "reviewer_family": chosen["family"],
            "source": active_source,
            "fallback_source_used": is_fallback_source,
            "fallback_index": fallback_index,
            "reverify": bool(args.reverify),
            "prev_report": str(prev_report_display) if prev_report_display else None,
            "prev_report_sha256": prev_report_sha256,
            "client_ref": client_ref,
            "lock_token": lock_token,
            "pid": pid,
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
            record["agent"] = active_target_meta.get("agent")
            record["model"] = active_target_meta.get("model")
            record["effort"] = active_target_meta.get("effort")
            record["route"] = active_target_meta.get("route")
            record["assistant"] = active_target_meta.get("assistant")
            record["fallback_target"] = delivery_info.get("fallback_target")

        def _commit_success(cur_state: dict[str, Any]) -> tuple[bool, tuple[bool, dict[str, Any] | None]]:
            triggered = cur_state.setdefault("triggered", {})
            existing = triggered.get(fp)
            if (
                not isinstance(existing, dict)
                or existing.get("status", "success") != "pending"
                or existing.get("client_ref") != client_ref
                or existing.get("lock_token") != lock_token
            ):
                return False, (False, dict(existing) if isinstance(existing, dict) else None)
            if existing.get("history"):
                record["history"] = existing["history"]
            triggered[fp] = record
            return True, (True, dict(record))

        def _after_commit_success(commit_res: tuple[bool, dict[str, Any] | None]) -> None:
            nonlocal lock_acquired
            committed_ok, _cur_rec = commit_res
            if committed_ok:
                remove_lock_if_matches(
                    lock_path,
                    expected_fp=fp,
                    expected_pid=pid,
                    expected_client_ref=client_ref,
                    expected_lock_token=lock_token,
                    allow_legacy_tokenless=False,
                )
                lock_acquired = False

        committed_ok, cur_rec_after = update_ledger_atomic(
            state_path, _commit_success, after_commit=_after_commit_success
        )
        if not committed_ok:
            print(json.dumps({
                "ok": False,
                "action": "ROUND_SUPERSEDED",
                "fp": fp,
                "fingerprint": fp,
                "client_ref": client_ref,
                "delivery_mode": actual_mode,
                "current_record": cur_rec_after,
                "orphaned_delivery": delivery_info,
                "error": "本轮派发返回时账本记录已被终结或由新轮次接管，已保持当前账本与锁文件原样。",
            }, ensure_ascii=False, indent=2))
            return 1

        summary["delivery_mode"] = actual_mode
        summary["client_ref"] = client_ref
        summary["lock_token"] = lock_token
        if fallback_from:
            summary["fallback_from"] = fallback_from
        summary.update(delivery_info)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        if lock_acquired and not keep_lock_for_mcp:
            release_lock_safely(
                lock_path,
                pid,
                expected_fp=fp,
                expected_client_ref=client_ref,
                expected_lock_token=lock_token,
                state_path=state_path,
            )


if __name__ == "__main__":
    raise SystemExit(main())
