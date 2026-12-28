#!/usr/bin/env python3
"""Mirasim reviewer & model-source configuration manager (v2 schema, v1 compatible).

Pure Python 3.10+ standard library CLI for:
  - Read-only model & provider source discovery (`--discover-models`) via
    `magpie-catalog.json` and optional Mirasim CLI (`ui-cli chat assistants list` /
    `ui-cli catalog --agent <A>` / `ui-cli agents`).
  - Listing configured reviewers, custom families, and multi-source fallback chains
    (`--list-reviewers`).
  - Registering custom model families (`--add-family`) with strict T1 `handoff_lib.py`
    validation rules (rejecting empty/whitespace/`UNKNOWN`/delimiter/bracket/built-in
    collisions).
  - Adding/updating reviewer assistants (`--add-reviewer`) and per-reviewer fallback
    provider sources (`--add-fallback`) with atomic UTF-8 (no BOM) + LF writes.
  - One-way bridging of `custom_families` from `review-assistants.json` into a target
    workspace's generic `handoff_config.json` (`--sync-handoff-config`), preserving all
    existing keys without creating any reverse dependency in the core skill layer.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

DEFAULT_CONFIG_PATH = Path.home() / ".mirasim" / "review-assistants.json"
DEFAULT_CATALOG_PATH = Path.home() / ".mirasim" / "magpie-catalog.json"
DEFAULT_PORT = 4970
DEFAULT_ROOM = "general"
CLI_TIMEOUT_SEC = 10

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

# Exact 14 built-in canonical families & alias rules aligned with core handoff_lib.py (v0.6.0)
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
BUILTIN_FAMILY_CASEFOLD: dict[str, str] = {c.casefold(): c for c in CANONICAL_FAMILIES}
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

UNKNOWN_FAMILY_TOKENS: frozenset[str] = frozenset({"unknown", "unk", "未知", "不明"})
EMPTY_FAMILY_TOKENS: frozenset[str] = frozenset({
    "",
    "unknown",
    "unk",
    "未知",
    "不明",
    "无",
    "未填",
    "待填",
    "略",
    "n/a",
    "na",
    "none",
    "null",
    "-",
    "—",
    "--",
    "tbd",
    "todo",
    "?",
    "空",
})
FAMILY_STRIP_CHARS = " \t\u3000—–-:：;；,，。/|.·()（）[]【】<>`'\""
FAMILY_FORBIDDEN_CHARS_RE = re.compile(r"[+＋、,，/;；&|｜()（）\[\]【】<>`'\"\r\n]")
V1_PAREN_FAMILY_RE = re.compile(r"^([^()]+?)[ \t]*\(([^()]+)\)$")
PLACEHOLDER_RE = re.compile(
    r"【待填|【TODO|TODO】|\[TODO\b|<TODO\b|YYYY-MM-DD|<fill|\[fill|<待填|\[待填",
    re.I,
)


def atomic_write_json(path: Path, data: Any) -> None:
    """Atomically write JSON as UTF-8 (no BOM) with LF line endings using tempfile + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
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


def resolve_config_path(override: str | None) -> Path:
    if override:
        return Path(override).expanduser()
    env_cfg = os.environ.get("MIRASIM_REVIEW_CONFIG")
    if env_cfg:
        return Path(env_cfg).expanduser()
    return DEFAULT_CONFIG_PATH


def resolve_mirasim_cmd_optional(override: str | None = None) -> tuple[list[str] | None, str | None]:
    """Locate Mirasim CLI without raising if missing; returns (cmd_list, error_message)."""
    if override:
        p = Path(override).expanduser()
        if p.exists():
            if p.suffix.lower() == ".py":
                return [sys.executable, "-B", str(p)], None
            return [str(p)], None
        found = shutil.which(override)
        if found:
            return [found], None
        return None, f"指定的 Mirasim CLI 不存在：{override}"

    env_override = os.environ.get("MIRASIM_CLI")
    if env_override:
        return resolve_mirasim_cmd_optional(env_override)

    home_bin = Path.home() / ".mirasim" / "bin"
    if os.name == "nt":
        candidates = (home_bin / "mirasim.cmd", home_bin / "mirasim.exe", home_bin / "mirasim")
    else:
        candidates = (home_bin / "mirasim",)

    for cand in candidates:
        if cand.is_file():
            return [str(cand)], None

    which = shutil.which("mirasim")
    if which:
        return [which], None

    return None, "未找到 Mirasim CLI（已探测 ~/.mirasim/bin/mirasim[.cmd] 与 PATH）"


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


def run_mirasim_json_safe(
    mirasim_cmd: list[str],
    port: int,
    subargs: list[str],
    timeout_sec: int = CLI_TIMEOUT_SEC,
) -> tuple[bool, Any, str]:
    """Invoke `mirasim ui-cli --port <N> ...` gracefully without raising on offline/timeout."""
    cmd = [*mirasim_cmd, "ui-cli", "--port", str(port), *subargs]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return False, None, f"command timed out after {timeout_sec}s"
    except OSError as exc:
        return False, None, f"failed to invoke CLI: {exc}"

    parsed = parse_json_any(proc.stdout)
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        return False, parsed, err
    if parsed is None:
        return False, None, "non-JSON output from CLI"
    return True, parsed, ""


def has_unicode_cf(raw: str) -> bool:
    """Return True if raw (or its NFKC form) contains any Unicode Cf format-control char (e.g. ZWSP, SHY, BOM)."""
    if any(unicodedata.category(ch) == "Cf" for ch in raw):
        return True
    nfkc = unicodedata.normalize("NFKC", raw)
    return any(unicodedata.category(ch) == "Cf" for ch in nfkc)


def strip_unicode_cf(raw: str) -> str:
    """Remove all Unicode Cf format-control characters."""
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Cf")


def nfkc_strip(raw: str) -> str:
    """Normalize compatibility/fullwidth homoglyphs via NFKC, strip Cf format controls, and trim whitespace."""
    return strip_unicode_cf(unicodedata.normalize("NFKC", raw)).strip()


def is_reserved_unknown(raw: str) -> bool:
    norm = nfkc_strip(raw)
    if not norm:
        return True
    low = norm.casefold()
    if low in EMPTY_FAMILY_TOKENS or low in UNKNOWN_FAMILY_TOKENS:
        return True
    if PLACEHOLDER_RE.search(norm):
        return True
    return False


def _custom_token_pattern(tok: str) -> str:
    esc = re.escape(tok)
    ch0, ch1 = tok[0], tok[-1]
    left = r"(?<![A-Za-z0-9_])" if (ch0.isascii() and (ch0.isalnum() or ch0 == "_")) else ""
    right = r"(?![A-Za-z0-9_])" if (ch1.isascii() and (ch1.isalnum() or ch1 == "_")) else ""
    return f"{left}{esc}{right}"


def match_all_builtin_families(token: str) -> set[str]:
    """Non-short-circuit match of token against all 14 built-in families and alias regexes."""
    norm = nfkc_strip(token)
    if not norm:
        return set()
    found: set[str] = set()
    canon = BUILTIN_FAMILY_CASEFOLD.get(norm.casefold())
    if canon is not None:
        found.add(canon)
    for fam, pat in FAMILY_ALIAS_PATTERNS:
        if pat.search(norm):
            found.add(fam)
    return found


def match_builtin_family_pattern(token: str) -> tuple[str | None, bool]:
    """Match token against built-in 14 families and alias regexes (aligned with handoff_lib.py)."""
    norm = nfkc_strip(token)
    if not norm:
        return None, False
    canon = BUILTIN_FAMILY_CASEFOLD.get(norm.casefold())
    if canon is not None:
        return canon, True
    for fam, pat in FAMILY_ALIAS_PATTERNS:
        if pat.fullmatch(norm):
            return fam, True
    matched = match_all_builtin_families(norm)
    if len(matched) == 1:
        return next(iter(matched)), False
    return None, False


def detect_all_families_in_text(
    text: str,
    custom_families: dict[str, list[str]] | None = None,
) -> set[str]:
    """Non-short-circuit scan for ALL matching built-in 14 + custom families in text."""
    norm = nfkc_strip(text)
    if not norm:
        return set()
    found: set[str] = match_all_builtin_families(norm)
    if custom_families:
        entries: list[tuple[str, int, str]] = []
        for canon, aliases in custom_families.items():
            c_norm = nfkc_strip(canon)
            if not c_norm:
                continue
            entries.append((c_norm, 0, canon))
            for a in aliases:
                a_norm = nfkc_strip(a)
                if a_norm:
                    entries.append((a_norm, 1, canon))
        norm_cf = norm.casefold()
        scan_text = norm
        for tok, _, canon in sorted(entries, key=lambda e: (-len(e[0]), e[1])):
            if norm_cf == tok.casefold():
                found.add(canon)
                continue
            pat_c = re.compile(_custom_token_pattern(tok), re.I)
            if pat_c.search(scan_text):
                found.add(canon)
                scan_text = pat_c.sub(" ", scan_text)
    return found


def _is_exact_family_token(
    token: str,
    custom_families: dict[str, list[str]] | None = None,
) -> bool:
    norm = nfkc_strip(token)
    if not norm:
        return False
    _, is_exact = match_builtin_family_pattern(norm)
    if is_exact:
        return True
    if custom_families:
        norm_cf = norm.casefold()
        for canon, aliases in custom_families.items():
            if norm_cf == nfkc_strip(canon).casefold():
                return True
            for a in aliases:
                if norm_cf == nfkc_strip(a).casefold():
                    return True
    return False


def resolve_v1_parenthetical_family(
    raw: str,
    custom_families: dict[str, list[str]] | None = None,
) -> tuple[str | None, str]:
    """Compat for v1 parenthetical family labels like 'OpenAI (GPT)' / '智谱 (GLM)'."""
    norm = nfkc_strip(raw)
    if "(" not in norm and ")" not in norm:
        return None, ""
    m = V1_PAREN_FAMILY_RE.match(norm)
    if not m:
        return None, "括号格式非法或存在嵌套/多余括号"
    outer = m.group(1).strip()
    inner = m.group(2).strip()
    if is_reserved_unknown(outer) or is_reserved_unknown(inner):
        return None, "括号内外均不允许为空或 UNKNOWN 保留词"
    if FAMILY_FORBIDDEN_CHARS_RE.search(outer) or FAMILY_FORBIDDEN_CHARS_RE.search(inner):
        return None, "括号内外均不允许包含非法分隔符或嵌套括号"
    outer_fams = detect_all_families_in_text(outer, custom_families)
    inner_fams = detect_all_families_in_text(inner, custom_families)
    if len(outer_fams) != 1 or len(inner_fams) != 1:
        return None, f"括号内外无法唯一归属单一已知家族（outer={sorted(outer_fams)}, inner={sorted(inner_fams)}）"
    outer_fam = next(iter(outer_fams))
    inner_fam = next(iter(inner_fams))
    if outer_fam.casefold() != inner_fam.casefold():
        return None, f"括号内外归属冲突（{outer_fam} != {inner_fam}）"
    return outer_fam, ""


def inspect_model_families(
    model_name: str,
    custom_families: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Separate gateway/source prefix from leaf model segment and scan all matching families fail-closed."""
    norm = nfkc_strip(model_name)
    unwrapped_norm = _unwrap_alias_token(norm)
    if is_reserved_unknown(norm) or not unwrapped_norm or is_reserved_unknown(unwrapped_norm):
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
        is_reserved_unknown(leaf)
        or is_reserved_unknown(colon_leaf)
        or not unwrapped_leaf
        or is_reserved_unknown(unwrapped_leaf)
        or not unwrapped_colon_leaf
        or is_reserved_unknown(unwrapped_colon_leaf)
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
    full_fams = detect_all_families_in_text(norm, custom_families)
    leaf_fams = detect_all_families_in_text(leaf, custom_families)
    prefix_fams: set[str] = set()
    for p_seg in prefixes:
        prefix_fams |= detect_all_families_in_text(p_seg, custom_families)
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
        if not prefixes or any(_is_exact_family_token(p_seg, custom_families) for p_seg in prefixes):
            derived = next(iter(all_fams))
    return {
        "valid_model_str": True,
        "reason": "ok" if derived is not None else "unidentifiable_model",
        "all_families": all_fams,
        "prefix_families": prefix_fams,
        "leaf_families": leaf_fams,
        "derived_family": derived,
        "ambiguous": False,
    }


def validate_custom_family_name(raw: object) -> tuple[str | None, str]:
    """Strictly validate a new custom family name (NFKC-normalized; rejects Cf/empty/space/UNKNOWN/illegal/built-in)."""
    if not isinstance(raw, str):
        return None, "家族名须为字符串"
    if has_unicode_cf(raw):
        return None, f"家族名 {raw!r} 禁止包含零宽/不可见格式控制字符（Unicode Cf）"
    s = nfkc_strip(raw)
    if not s:
        return None, "家族名不能为空"
    if re.search(r"\s", s):
        return None, f"家族名 {s!r} 不能包含空白字符"
    if PLACEHOLDER_RE.search(s):
        return None, f"家族名 {s!r} 不能为占位符"
    low = s.casefold()
    if low in EMPTY_FAMILY_TOKENS or low in UNKNOWN_FAMILY_TOKENS:
        return None, f"禁止使用空/未知保留词 {s!r}"
    if FAMILY_FORBIDDEN_CHARS_RE.search(s):
        return None, f"家族名 {s!r} 包含非法分隔符、括号、引号或换行"
    if s[0] in FAMILY_STRIP_CHARS or s[-1] in FAMILY_STRIP_CHARS:
        return None, f"家族名 {s!r} 首尾不能包含会被归一化剥离的标点符号"
    builtin_all = match_all_builtin_families(s)
    if len(builtin_all) > 1:
        return None, f"家族名 {s!r} 同时命中多个内置家族 {sorted(builtin_all)}"
    if len(builtin_all) == 1:
        builtin_canon = next(iter(builtin_all))
        return (
            None,
            f"家族名 {s!r} 与内置家族 {builtin_canon!r} 冲突（会被内置规则抢占）；内置家族无需通过 --add-family 重复注册",
        )
    return s, ""


def validate_custom_family_alias(raw: object, *, target_canon: str | None = None) -> tuple[str | None, str]:
    """Strictly validate a custom family alias (NFKC-normalized; rejects Cf/empty/space/UNKNOWN/illegal/built-in conflict)."""
    if not isinstance(raw, str):
        return None, "别名须为字符串"
    if has_unicode_cf(raw):
        return None, f"别名 {raw!r} 禁止包含零宽/不可见格式控制字符（Unicode Cf）"
    s = nfkc_strip(raw)
    if not s:
        return None, "别名不能为空"
    if re.search(r"\s", s):
        return None, f"别名 {s!r} 不能包含空白字符"
    if PLACEHOLDER_RE.search(s):
        return None, f"别名 {s!r} 不能为占位符"
    low = s.casefold()
    if low in EMPTY_FAMILY_TOKENS or low in UNKNOWN_FAMILY_TOKENS:
        return None, f"禁止使用空/未知保留词 {s!r}"
    if FAMILY_FORBIDDEN_CHARS_RE.search(s):
        return None, f"别名 {s!r} 包含非法分隔符、括号、引号或换行"
    if s[0] in FAMILY_STRIP_CHARS or s[-1] in FAMILY_STRIP_CHARS:
        return None, f"别名 {s!r} 首尾不能包含会被归一化剥离的标点符号"
    builtin_all = match_all_builtin_families(s)
    if len(builtin_all) > 1:
        return None, f"别名 {s!r} 同时命中多个内置家族 {sorted(builtin_all)}"
    if len(builtin_all) == 1:
        builtin_canon = next(iter(builtin_all))
        if builtin_canon != target_canon:
            return (
                None,
                f"别名 {s!r} 命中内置家族 {builtin_canon!r}，与自定义家族 {target_canon or ''!r} 冲突并会被内置规则抢占",
            )
    return s, ""


def parse_comma_list(raw: str | None) -> list[str]:
    if raw is None:
        return []
    return [part.strip() for part in raw.split(",")]


def load_raw_config(cfg_path: Path, *, allow_missing: bool = False) -> dict[str, Any]:
    if not cfg_path.is_file():
        if allow_missing:
            return {
                "version": 2,
                "default_port": DEFAULT_PORT,
                "default_room": DEFAULT_ROOM,
                "default_order": {
                    "code_and_analysis": [],
                    "prose_and_report": [],
                },
                "prose_keywords": list(DEFAULT_PROSE_KEYWORDS),
                "custom_families": {},
                "assistants": {},
            }
        raise SystemExit(
            f"[ERROR] 未找到复核助手配置文件：{cfg_path}\n"
            "请先复制 review-assistants.example.json 或使用 --config 指定路径。"
        )
    try:
        raw = json.loads(cfg_path.read_bytes().decode("utf-8-sig"))
    except Exception as exc:
        raise SystemExit(f"[ERROR] 解析复核助手配置失败（{cfg_path}）：{exc}") from exc
    if not isinstance(raw, dict):
        raise SystemExit(f"[ERROR] 配置文件顶层须为 JSON 对象：{cfg_path}")
    return raw


def normalize_custom_families_dict(raw_cf: Any) -> dict[str, list[str]]:
    """Return active non-empty custom_families map for regex/family matching only (never overwrites raw disk map)."""
    if not isinstance(raw_cf, dict):
        return {}
    out: dict[str, list[str]] = {}
    for k, v in raw_cf.items():
        if not isinstance(k, str) or not nfkc_strip(k) or not isinstance(v, list):
            continue
        aliases: list[str] = []
        seen: set[str] = set()
        for item in v:
            if isinstance(item, str) and nfkc_strip(item):
                a = nfkc_strip(item)
                if a.casefold() not in seen:
                    seen.add(a.casefold())
                    aliases.append(a)
        if aliases:
            out[nfkc_strip(k)] = aliases
    return out


def preserve_custom_families_raw(raw_cf: Any) -> dict[str, Any]:
    """Return a shallow copy of raw custom_families preserving pre-existing entries (including empty alias lists)."""
    if not isinstance(raw_cf, dict):
        return {}
    return {k: (list(v) if isinstance(v, list) else v) for k, v in raw_cf.items()}


def resolve_reviewer_family(
    raw_family: str,
    custom_families: dict[str, list[str]],
    *,
    allow_unregistered_existing: bool = False,
) -> str:
    """Validate and normalize a reviewer's family against 14 built-ins or registered custom_families (v1 paren compat)."""
    s = nfkc_strip(raw_family)
    if not s:
        raise SystemExit("[ERROR] --family 不能为空。")
    if is_reserved_unknown(s):
        raise SystemExit(f"[ERROR] --family 禁止使用空或 UNKNOWN 保留词：{raw_family!r}")

    paren_canon, paren_err = resolve_v1_parenthetical_family(s, custom_families)
    if paren_err:
        raise SystemExit(f"[ERROR] --family {raw_family!r} 无效：{paren_err}")
    if paren_canon is not None:
        return paren_canon

    if re.search(r"\s", s):
        raise SystemExit(f"[ERROR] --family {s!r} 不能包含空白字符。")
    if FAMILY_FORBIDDEN_CHARS_RE.search(s):
        raise SystemExit(f"[ERROR] --family {s!r} 包含非法分隔符或括号字符。")

    # 1. Exact built-in canonical name or exact built-in alias match
    builtin_all = match_all_builtin_families(s)
    if len(builtin_all) > 1:
        raise SystemExit(f"[ERROR] --family {s!r} 同时命中多个内置家族 {sorted(builtin_all)}。")
    builtin_canon, is_exact = match_builtin_family_pattern(s)
    if builtin_canon is not None and is_exact:
        return builtin_canon

    # 2. Registered custom_families key (case-insensitive)
    for cf_key in custom_families:
        if nfkc_strip(cf_key).casefold() == s.casefold():
            return cf_key

    if allow_unregistered_existing:
        clean_k, k_err = validate_custom_family_name(s)
        if clean_k is not None:
            return clean_k

    raise SystemExit(
        f"[ERROR] 未识别的复核家族 {s!r}（不属于内置 14 家族，也未在 custom_families 中注册）；"
        f"请先运行 --add-family {s} --aliases <alias1,alias2> 注册该自定义家族。"
    )


_ALIAS_WRAPPER_CHARS = "`\"'“”()（）[]【】 \t\r\n"


def _unwrap_alias_token(tok: str) -> str:
    """Iteratively strip outer wrapper punctuation, whitespace, and leading `@` until stable."""
    cur = tok
    while True:
        nxt = cur.strip(_ALIAS_WRAPPER_CHARS).lstrip("@").strip(_ALIAS_WRAPPER_CHARS)
        if nxt == cur:
            return cur
        cur = nxt


def _is_skill_repo_marker_dir(d: Path) -> list[str]:
    """Return skill-repo marker descriptions matched by directory `d` itself (empty if not a skill repo)."""
    hit: list[str] = []
    if (d / "assets" / "handoff_lib.py").is_file():
        hit.append("存在 assets/handoff_lib.py")
    if (d / "SKILL.md").is_file() and (
        (d / "assets" / "协作规矩.md").is_file() or (d / "assets" / "mirasim").is_dir()
    ):
        hit.append("存在 SKILL.md + assets/ 技能仓结构")
    if (d / "handoff_lib.py").is_file() and (d / "协作规矩.md").is_file():
        hit.append("位于技能仓 assets/ 通用核心层目录")
    return hit


def find_assistant_key(assistants: dict[str, Any], target_id: str) -> str | None:
    target_cf = target_id.strip().casefold()
    for key, val in assistants.items():
        if str(key).casefold() == target_cf:
            return str(key)
        if isinstance(val, dict) and str(val.get("id") or "").strip().casefold() == target_cf:
            return str(key)
    return None


def _normalize_v1_sources(
    existing_item: dict[str, Any],
) -> tuple[dict[str, Any], str | None, list[dict[str, Any]], bool]:
    """Normalize an assistant entry's (prompt_fallback, primary_source, fallbacks), migrating v1 `sources[]`.

    Follows exact `trigger_review.load_config()` read semantics (`prompt_fallback.source` takes
    precedence over top-level `item["source"]`) so updating a v1 assistant preserves primary
    source label, effort/route/assistant, and all backup fallbacks identically.
    Fails closed on malformed containers (`prompt_fallback`, `fallbacks`, `sources`) or non-dict entries.
    Returns `(pf, primary_source, fallbacks, migrated_from_v1_sources)`.
    """
    raw_pf = existing_item.get("prompt_fallback")
    if raw_pf is not None and not isinstance(raw_pf, dict):
        raise SystemExit(f"[ERROR] 既有 prompt_fallback 须为 JSON 对象：{raw_pf!r}")
    pf: dict[str, Any] = dict(raw_pf) if isinstance(raw_pf, dict) else {}

    pf_raw_src = pf.get("source")
    top_raw_src = existing_item.get("source")
    if pf_raw_src is not None:
        if not isinstance(pf_raw_src, str):
            raise SystemExit(f"[ERROR] 既有 prompt_fallback.source 须为字符串：{pf_raw_src!r}")
        if has_unicode_cf(pf_raw_src):
            raise SystemExit(
                f"[ERROR] 既有 prompt_fallback.source 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{pf_raw_src!r}"
            )
    if top_raw_src is not None:
        if not isinstance(top_raw_src, str):
            raise SystemExit(f"[ERROR] 既有 source 须为字符串：{top_raw_src!r}")
        if has_unicode_cf(top_raw_src):
            raise SystemExit(
                f"[ERROR] 既有 source 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{top_raw_src!r}"
            )
    pf_src = nfkc_strip(pf_raw_src) if isinstance(pf_raw_src, str) and nfkc_strip(pf_raw_src) else None
    top_src = nfkc_strip(top_raw_src) if isinstance(top_raw_src, str) and nfkc_strip(top_raw_src) else None
    primary_source = pf_src or top_src
    if primary_source:
        pf["source"] = primary_source

    raw_fallbacks = existing_item.get("fallbacks")
    raw_sources = existing_item.get("sources")
    if raw_fallbacks is not None and not isinstance(raw_fallbacks, list):
        raise SystemExit(f"[ERROR] 既有 fallbacks 须为列表：{raw_fallbacks!r}")
    if raw_sources is not None and not isinstance(raw_sources, list):
        raise SystemExit(f"[ERROR] 既有 sources 须为列表：{raw_sources!r}")

    if isinstance(raw_fallbacks, list) and len(raw_fallbacks) > 0:
        norm_fbs: list[dict[str, Any]] = []
        for idx, fb in enumerate(raw_fallbacks):
            if not isinstance(fb, dict):
                raise SystemExit(f"[ERROR] 既有 fallbacks[{idx}] 须为 JSON 对象：{fb!r}")
            fb_copy = dict(fb)
            if fb_copy.get("source") is None or (isinstance(fb_copy.get("source"), str) and fb_copy["source"] == ""):
                fb_copy["source"] = f"fallback-{idx}"
            norm_fbs.append(fb_copy)
        return pf, primary_source, norm_fbs, False

    def _extract_src_label(entry_dict: dict[str, Any], idx_label: int) -> str | None:
        s_raw = entry_dict.get("source")
        n_raw = entry_dict.get("name")
        if s_raw is not None:
            if not isinstance(s_raw, str):
                raise SystemExit(f"[ERROR] 既有 sources[{idx_label}].source 须为字符串：{s_raw!r}")
            if has_unicode_cf(s_raw):
                raise SystemExit(
                    f"[ERROR] 既有 sources[{idx_label}].source 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{s_raw!r}"
                )
        if n_raw is not None:
            if not isinstance(n_raw, str):
                raise SystemExit(f"[ERROR] 既有 sources[{idx_label}].name 须为字符串：{n_raw!r}")
            if has_unicode_cf(n_raw):
                raise SystemExit(
                    f"[ERROR] 既有 sources[{idx_label}].name 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{n_raw!r}"
                )
        s_val = nfkc_strip(s_raw) if isinstance(s_raw, str) and nfkc_strip(s_raw) else None
        n_val = nfkc_strip(n_raw) if isinstance(n_raw, str) and nfkc_strip(n_raw) else None
        return s_val or n_val

    if isinstance(raw_sources, list) and len(raw_sources) > 0:
        source_dicts: list[dict[str, Any]] = []
        for idx, s in enumerate(raw_sources):
            if not isinstance(s, dict):
                raise SystemExit(f"[ERROR] 既有 sources[{idx}] 须为 JSON 对象：{s!r}")
            source_dicts.append(dict(s))
        if source_dicts:
            fallbacks: list[dict[str, Any]] = []
            if not pf.get("agent") and not pf.get("assistant"):
                first_src = dict(source_dicts[0])
                pf.update(first_src)
                first_label = _extract_src_label(first_src, 0)
                if first_label:
                    primary_source = first_label
                    pf["source"] = first_label
                for idx, fb_item in enumerate(source_dicts[1:]):
                    fb_copy = dict(fb_item)
                    fb_label = _extract_src_label(fb_copy, idx + 1)
                    fb_copy["source"] = fb_label or f"fallback-{idx}"
                    fallbacks.append(fb_copy)
            else:
                for idx, fb_item in enumerate(source_dicts):
                    fb_copy = dict(fb_item)
                    fb_label = _extract_src_label(fb_copy, idx) or ""
                    if (
                        primary_source
                        and fb_label.lower() == primary_source.lower()
                        and fb_copy.get("model") == pf.get("model")
                        and fb_copy.get("agent") == pf.get("agent")
                    ):
                        continue
                    fb_copy["source"] = fb_label or f"fallback-{len(fallbacks)}"
                    fallbacks.append(fb_copy)
            return pf, primary_source, fallbacks, True

    return pf, primary_source, [], False


def _validate_reviewer_sources_for_write(
    reviewer_key: str,
    norm_family: str,
    prompt_fallback: dict[str, Any],
    fallbacks: list[Any],
    custom_families: dict[str, list[str]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fail-closed pre-write validation over BOTH `prompt_fallback` and every `fallbacks[]` entry.

    Validates all inherited, migrated, and newly constructed delivery sources before writing to disk
    so tainted `agent`, `model`, `source`, `family`, `effort`, `route`, or `assistant` values are
    rejected without mutating the config file. Preserves valid dict fields unchanged.
    """
    str_fields = ("source", "agent", "model", "family", "effort", "route", "assistant")

    if not isinstance(prompt_fallback, dict):
        raise SystemExit(f"[ERROR] 复核助手 {reviewer_key!r} 的 prompt_fallback 须为 JSON 对象。")

    for fname in str_fields:
        fval = prompt_fallback.get(fname)
        if fval is not None:
            if not isinstance(fval, str):
                raise SystemExit(
                    f"[ERROR] 复核助手 {reviewer_key!r} 的 prompt_fallback.{fname} 须为字符串：{fval!r}"
                )
            if has_unicode_cf(fval):
                raise SystemExit(
                    f"[ERROR] 复核助手 {reviewer_key!r} 的 prompt_fallback.{fname} 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{fval!r}"
                )

    pf_use_assistant = bool(prompt_fallback.get("use_assistant", False))
    pf_agent_raw = prompt_fallback.get("agent")
    pf_model_raw = prompt_fallback.get("model")

    pf_explicit_fam: str | None = None
    if prompt_fallback.get("family") is not None:
        pf_explicit_fam = resolve_reviewer_family(prompt_fallback["family"], custom_families)
        if pf_explicit_fam.casefold() != norm_family.casefold():
            raise SystemExit(
                f"[ERROR] 复核助手 {reviewer_key!r} 的 prompt_fallback.family {prompt_fallback['family']!r}（解析为 {pf_explicit_fam!r}）与声明家族 {norm_family!r} 不一致，拒绝写入。"
            )

    if pf_agent_raw is not None:
        _validate_alias_or_ident_token(
            pf_agent_raw,
            f"复核助手 {reviewer_key!r} 的 prompt_fallback.agent",
            forbid_spaces=True,
        )
    elif not pf_use_assistant:
        raise SystemExit(
            f"[ERROR] 复核助手 {reviewer_key!r} 的 prompt_fallback.agent 缺失（非 use_assistant 模式必填）。"
        )

    if pf_model_raw is not None:
        pf_model = _validate_alias_or_ident_token(
            pf_model_raw,
            f"复核助手 {reviewer_key!r} 的 prompt_fallback.model",
            forbid_spaces=True,
        )
        pf_model_info = inspect_model_families(pf_model, custom_families)
        if not pf_model_info["valid_model_str"]:
            raise SystemExit(
                f"[ERROR] 复核助手 {reviewer_key!r} 的 prompt_fallback.model {pf_model_raw!r} 命中空/UNKNOWN 保留词或占位符，拒绝写入。"
            )
        if pf_model_info["ambiguous"]:
            raise SystemExit(
                f"[ERROR] 复核助手 {reviewer_key!r} 的 prompt_fallback.model {pf_model!r} 同时命中多个冲突模型家族 {sorted(pf_model_info['all_families'])}，拒绝写入。"
            )
        pf_mismatched = sorted(
            f for f in pf_model_info["all_families"] if f.casefold() != norm_family.casefold()
        )
        if pf_mismatched:
            raise SystemExit(
                f"[ERROR] 复核助手 {reviewer_key!r} 的 prompt_fallback.model {pf_model!r} 命中模型家族 {pf_mismatched}，与声明家族 {norm_family!r} 冲突，拒绝写入。"
            )
        if pf_model_info["derived_family"] is None and pf_explicit_fam is None:
            raise SystemExit(
                f"[ERROR] 复核助手 {reviewer_key!r} 的主来源 prompt_fallback.model {pf_model!r} "
                f"无法自动识别归属家族且缺少有效显式 family；fail-closed 拒绝写入。"
                f"请先为主来源补齐 --family {norm_family} 或注册对应自定义家族。"
            )
    else:
        raise SystemExit(
            f"[ERROR] 复核助手 {reviewer_key!r} 的 prompt_fallback.model 缺失或为 null（无论 use_assistant 是否启用，均须提供非空有效模型名并通过家族校验）。"
        )

    if prompt_fallback.get("source") is not None:
        _validate_alias_or_ident_token(
            prompt_fallback["source"],
            f"复核助手 {reviewer_key!r} 的 prompt_fallback.source",
            forbid_spaces=False,
        )
    if prompt_fallback.get("assistant") is not None:
        _validate_optional_str_flag(
            prompt_fallback["assistant"],
            f"复核助手 {reviewer_key!r} 的 prompt_fallback.assistant",
            forbid_unknown=True,
        )
    if prompt_fallback.get("effort") is not None:
        _validate_optional_str_flag(
            prompt_fallback["effort"],
            f"复核助手 {reviewer_key!r} 的 prompt_fallback.effort",
            forbid_unknown=False,
        )
    if prompt_fallback.get("route") is not None:
        _validate_optional_str_flag(
            prompt_fallback["route"],
            f"复核助手 {reviewer_key!r} 的 prompt_fallback.route",
            forbid_unknown=False,
        )

    if not isinstance(fallbacks, list):
        raise SystemExit(f"[ERROR] 复核助手 {reviewer_key!r} 的 fallbacks 须为列表。")

    validated_fallbacks: list[dict[str, Any]] = []
    for fb_idx, fb in enumerate(fallbacks):
        if not isinstance(fb, dict):
            raise SystemExit(
                f"[ERROR] 复核助手 {reviewer_key!r} 的既有备选来源 fallbacks[{fb_idx}] 须为 JSON 对象：{fb!r}"
            )
        for fname in str_fields:
            fval = fb.get(fname)
            if fval is not None:
                if not isinstance(fval, str):
                    raise SystemExit(
                        f"[ERROR] 既有备选来源 fallbacks[{fb_idx}].{fname} 须为字符串：{fval!r}"
                    )
                if has_unicode_cf(fval):
                    raise SystemExit(
                        f"[ERROR] 既有备选来源 fallbacks[{fb_idx}].{fname} 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{fval!r}"
                    )

        _validate_alias_or_ident_token(
            fb.get("source"),
            f"既有备选来源 fallbacks[{fb_idx}].source",
            forbid_spaces=False,
        )

        fb_use_assistant = bool(fb.get("use_assistant", False))
        fb_agent_raw = fb.get("agent")
        fb_model_raw = fb.get("model")

        fb_explicit_fam: str | None = None
        if fb.get("family") is not None:
            fb_explicit_fam = resolve_reviewer_family(fb["family"], custom_families)
            if fb_explicit_fam.casefold() != norm_family.casefold():
                raise SystemExit(
                    f"[ERROR] 既有备选来源 fallbacks[{fb_idx}].family {fb['family']!r}（解析为 {fb_explicit_fam!r}）与声明家族 {norm_family!r} 不一致，拒绝写入。"
                )

        if fb_agent_raw is not None:
            _validate_alias_or_ident_token(
                fb_agent_raw,
                f"既有备选来源 fallbacks[{fb_idx}].agent",
                forbid_spaces=True,
            )
        elif not fb_use_assistant:
            raise SystemExit(
                f"[ERROR] 既有备选来源 fallbacks[{fb_idx}].agent 缺失（非 use_assistant 模式必填）。"
            )

        if fb_model_raw is not None:
            fb_model = _validate_alias_or_ident_token(
                fb_model_raw,
                f"既有备选来源 fallbacks[{fb_idx}].model",
                forbid_spaces=True,
            )
            fb_model_info = inspect_model_families(fb_model, custom_families)
            if not fb_model_info["valid_model_str"]:
                raise SystemExit(
                    f"[ERROR] 既有备选来源 fallbacks[{fb_idx}].model {fb_model_raw!r} 命中空/UNKNOWN 保留词或占位符，拒绝写入。"
                )
            if fb_model_info["ambiguous"]:
                raise SystemExit(
                    f"[ERROR] 既有备选来源 fallbacks[{fb_idx}].model {fb_model!r} 同时命中多个冲突模型家族 {sorted(fb_model_info['all_families'])}，拒绝写入。"
                )
            fb_mismatched = sorted(
                f for f in fb_model_info["all_families"] if f.casefold() != norm_family.casefold()
            )
            if fb_mismatched:
                raise SystemExit(
                    f"[ERROR] 既有备选来源 fallbacks[{fb_idx}].model {fb_model!r} 命中模型家族 {fb_mismatched}，与声明家族 {norm_family!r} 冲突，拒绝写入。"
                )
            if fb_model_info["derived_family"] is None and fb_explicit_fam is None:
                raise SystemExit(
                    f"[ERROR] 既有备选来源 fallbacks[{fb_idx}].model {fb_model!r} "
                    f"无法自动识别归属家族且缺少有效显式 family；fail-closed 拒绝写入。"
                    f"请先通过 --add-fallback --update 补齐 --family {norm_family} 或注册对应自定义家族。"
                )
        else:
            raise SystemExit(
                f"[ERROR] 既有备选来源 fallbacks[{fb_idx}].model 缺失或为 null（无论 use_assistant 是否启用，均须提供非空有效模型名并通过家族校验）。"
            )

        if fb.get("assistant") is not None:
            _validate_optional_str_flag(
                fb["assistant"],
                f"既有备选来源 fallbacks[{fb_idx}].assistant",
                forbid_unknown=True,
            )
        if fb.get("effort") is not None:
            _validate_optional_str_flag(
                fb["effort"],
                f"既有备选来源 fallbacks[{fb_idx}].effort",
                forbid_unknown=False,
            )
        if fb.get("route") is not None:
            _validate_optional_str_flag(
                fb["route"],
                f"既有备选来源 fallbacks[{fb_idx}].route",
                forbid_unknown=False,
            )

        validated_fallbacks.append(fb)

    return prompt_fallback, validated_fallbacks


def _validate_alias_or_ident_token(
    raw_val: Any,
    field_label: str,
    *,
    forbid_spaces: bool = False,
) -> str:
    """Unified fail-closed validator for reviewer id/uid/name/aliases/agent/model/source tokens.

    Rejects non-str, Unicode Cf format-control chars, empty after NFKC strip, optional internal
    whitespace, empty after `_unwrap_alias_token`, and reserved UNKNOWN tokens (raw or unwrapped).
    """
    if not isinstance(raw_val, str):
        raise SystemExit(f"[ERROR] {field_label} 须为非空字符串：{raw_val!r}")
    if has_unicode_cf(raw_val):
        raise SystemExit(
            f"[ERROR] {field_label} 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{raw_val!r}"
        )
    norm = nfkc_strip(raw_val)
    if not norm:
        raise SystemExit(f"[ERROR] {field_label} 不能为空或纯空白：{raw_val!r}")
    if forbid_spaces and (re.search(r"\s", raw_val.strip()) or re.search(r"\s", norm)):
        raise SystemExit(f"[ERROR] {field_label} 不能包含内部空白字符：{raw_val!r}")
    unwrapped = _unwrap_alias_token(norm)
    if not unwrapped or is_reserved_unknown(norm) or is_reserved_unknown(unwrapped):
        raise SystemExit(
            f"[ERROR] {field_label} 禁止使用空、纯包装或 UNKNOWN 保留词：{raw_val!r}"
        )
    return norm


def _validate_optional_str_flag(
    raw_val: str | None,
    flag_label: str,
    *,
    forbid_unknown: bool = False,
    forbid_spaces: bool = False,
) -> str | None:
    """Validate an optional CLI string flag: reject Cf, reject whitespace-only non-empty strings, optional UNKNOWN/space check."""
    if raw_val is None:
        return None
    if has_unicode_cf(raw_val):
        raise SystemExit(
            f"[ERROR] {flag_label} 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{raw_val!r}"
        )
    if raw_val == "":
        return None
    norm = nfkc_strip(raw_val)
    if not norm:
        raise SystemExit(f"[ERROR] {flag_label} 不能为空白字符串：{raw_val!r}")
    if forbid_spaces and (re.search(r"\s", raw_val.strip()) or re.search(r"\s", norm)):
        raise SystemExit(f"[ERROR] {flag_label} 不能包含空白字符：{raw_val!r}")
    if forbid_unknown:
        unwrapped = _unwrap_alias_token(norm)
        if not unwrapped or is_reserved_unknown(norm) or is_reserved_unknown(unwrapped):
            raise SystemExit(f"[ERROR] {flag_label} 禁止使用空、纯包装或 UNKNOWN 保留词：{raw_val!r}")
    return norm


def handle_discover_models(args: argparse.Namespace) -> int:
    catalog_path = Path(args.catalog_path).expanduser() if args.catalog_path else DEFAULT_CATALOG_PATH
    warnings: list[str] = []

    # 1. Read-only magpie-catalog.json discovery
    catalog_section: dict[str, Any] = {
        "available": False,
        "path": str(catalog_path),
        "updated_at": None,
        "total_entries": 0,
        "grouped_count": 0,
        "grouped_models": [],
        "error": None,
    }
    if not catalog_path.is_file():
        catalog_section["error"] = f"catalog file not found: {catalog_path}"
        warnings.append(catalog_section["error"])
    else:
        try:
            raw_cat = json.loads(catalog_path.read_bytes().decode("utf-8-sig"))
        except Exception as exc:
            catalog_section["error"] = f"failed to parse catalog JSON: {exc}"
            warnings.append(catalog_section["error"])
        else:
            if not isinstance(raw_cat, dict) or not isinstance(raw_cat.get("models"), list):
                catalog_section["error"] = "invalid catalog schema: expected object with 'models' list"
                warnings.append(catalog_section["error"])
            else:
                models_list = raw_cat["models"]
                groups: dict[str, dict[str, Any]] = {}
                valid_count = 0
                for item in models_list:
                    if not isinstance(item, dict):
                        continue
                    mid = str(item.get("id") or "").strip()
                    provider = str(item.get("provider") or "").strip() or "unknown"
                    display_name = str(item.get("displayName") or mid).strip()
                    if not mid and not display_name:
                        continue
                    valid_count += 1
                    gkey = display_name.casefold()
                    grp = groups.get(gkey)
                    if grp is None:
                        grp = {
                            "displayName": display_name,
                            "providers": [],
                            "entries": [],
                        }
                        groups[gkey] = grp
                    if provider not in grp["providers"]:
                        grp["providers"].append(provider)
                    grp["entries"].append({
                        "id": mid,
                        "provider": provider,
                        "reasoningLevels": item.get("reasoningLevels") if isinstance(item.get("reasoningLevels"), list) else [],
                        "contextWindow": item.get("contextWindow"),
                        "maxOutputTokens": item.get("maxOutputTokens"),
                        "supportsImageInput": bool(item.get("supportsImageInput", False)),
                    })

                grouped_list: list[dict[str, Any]] = []
                for grp in sorted(groups.values(), key=lambda g: g["displayName"].casefold()):
                    grp["providers"].sort()
                    grp["multi_source"] = len(grp["providers"]) > 1
                    grouped_list.append(grp)

                catalog_section["available"] = True
                catalog_section["updated_at"] = raw_cat.get("at")
                catalog_section["total_entries"] = valid_count
                catalog_section["grouped_count"] = len(grouped_list)
                catalog_section["grouped_models"] = grouped_list

    # 2. Optional read-only Mirasim CLI discovery
    mirasim_cmd, cmd_err = resolve_mirasim_cmd_optional(args.mirasim_bin)
    cli_section: dict[str, Any] = {
        "available": False,
        "cmd": mirasim_cmd,
        "port": int(args.port),
        "chat_assistants": None,
        "agent_catalog": None,
        "agents": None,
        "errors": [],
    }
    if mirasim_cmd is None:
        if cmd_err:
            cli_section["errors"].append(cmd_err)
            warnings.append(cmd_err)
    else:
        any_ok = False
        ok_ca, ca_data, ca_err = run_mirasim_json_safe(
            mirasim_cmd, int(args.port), ["chat", "assistants", "list"]
        )
        if ok_ca:
            cli_section["chat_assistants"] = ca_data
            any_ok = True
        else:
            cli_section["errors"].append(f"chat assistants list: {ca_err}")

        if args.agent:
            ok_cat, cat_data, cat_err = run_mirasim_json_safe(
                mirasim_cmd, int(args.port), ["catalog", "--agent", args.agent]
            )
            if ok_cat:
                cli_section["agent_catalog"] = cat_data
                any_ok = True
            else:
                cli_section["errors"].append(f"catalog --agent {args.agent}: {cat_err}")
        else:
            ok_ag, ag_data, ag_err = run_mirasim_json_safe(
                mirasim_cmd, int(args.port), ["agents"]
            )
            if ok_ag:
                cli_section["agents"] = ag_data
                any_ok = True
            else:
                cli_section["errors"].append(f"agents: {ag_err}")

        cli_section["available"] = any_ok
        if not any_ok:
            warnings.append("Mirasim CLI unreachable or offline; returned catalog-only results.")

    print(json.dumps({
        "ok": True,
        "action": "DISCOVER_MODELS",
        "agent_filter": args.agent,
        "catalog": catalog_section,
        "cli": cli_section,
        "warnings": warnings,
    }, ensure_ascii=False, indent=2))
    return 0


def handle_list_reviewers(args: argparse.Namespace) -> int:
    cfg_path = resolve_config_path(args.config)
    raw = load_raw_config(cfg_path, allow_missing=False)
    version = int(raw.get("version") or 1)
    custom_families = preserve_custom_families_raw(raw.get("custom_families"))
    default_order = raw.get("default_order") if isinstance(raw.get("default_order"), dict) else {}
    raw_assistants = raw.get("assistants") if isinstance(raw.get("assistants"), dict) else {}

    reviewers: list[dict[str, Any]] = []
    for key, item in raw_assistants.items():
        if not isinstance(item, dict):
            continue
        pf, primary_source, fallbacks, _ = _normalize_v1_sources(item)
        reviewers.append({
            "id": str(item.get("id") or key),
            "uid": str(item.get("uid") or f"ai-{item.get('id') or key}"),
            "name": str(item.get("name") or item.get("id") or key),
            "family": str(item.get("family") or ""),
            "aliases": list(item.get("aliases") or []),
            "source": primary_source,
            "prompt_fallback": pf,
            "fallbacks": fallbacks,
        })

    print(json.dumps({
        "ok": True,
        "action": "LIST_REVIEWERS",
        "config_path": str(cfg_path),
        "version": version,
        "default_port": int(raw.get("default_port") or DEFAULT_PORT),
        "default_room": str(raw.get("default_room") or DEFAULT_ROOM),
        "custom_families": custom_families,
        "default_order": default_order,
        "reviewers_count": len(reviewers),
        "reviewers": reviewers,
    }, ensure_ascii=False, indent=2))
    return 0


def handle_add_family(args: argparse.Namespace) -> int:
    cfg_path = resolve_config_path(args.config)
    fam_name, err = validate_custom_family_name(args.add_family)
    if fam_name is None:
        raise SystemExit(f"[ERROR] 无效的自定义家族名：{err}")

    if args.aliases is None:
        raise SystemExit("[ERROR] --add-family 需要同时提供 --aliases <a1,a2,...>。")
    if has_unicode_cf(args.aliases):
        raise SystemExit(f"[ERROR] --aliases 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{args.aliases!r}")
    if not args.aliases.strip():
        raise SystemExit("[ERROR] --aliases 不能为空或纯空白，须提供至少一个有效别名。")
    raw_aliases = args.aliases.split(",")
    if not raw_aliases or any(not part.strip() for part in raw_aliases):
        raise SystemExit(f"[ERROR] --aliases 包含空项或纯空白项：{args.aliases!r}")

    valid_aliases: list[str] = []
    seen_cf: set[str] = set()
    for raw_a in raw_aliases:
        clean_a, a_err = validate_custom_family_alias(raw_a, target_canon=fam_name)
        if clean_a is None:
            raise SystemExit(f"[ERROR] 无效的家族别名 {raw_a!r}：{a_err}")
        if clean_a.casefold() not in seen_cf:
            seen_cf.add(clean_a.casefold())
            valid_aliases.append(clean_a)

    raw = load_raw_config(cfg_path, allow_missing=True)
    # Preserve pre-existing custom_families verbatim (including empty-alias entries)
    preserved_cf = preserve_custom_families_raw(raw.get("custom_families"))
    active_cf = normalize_custom_families_dict(preserved_cf)

    # Find case-insensitive existing custom family key if present
    target_key = fam_name
    for k in preserved_cf:
        if isinstance(k, str) and nfkc_strip(k).casefold() == fam_name.casefold():
            target_key = k
            break

    # Reject alias collision with OTHER custom families
    for other_k, other_aliases in active_cf.items():
        if nfkc_strip(other_k).casefold() == nfkc_strip(target_key).casefold():
            continue
        other_tokens = {nfkc_strip(other_k).casefold()} | {nfkc_strip(a).casefold() for a in other_aliases}
        if nfkc_strip(target_key).casefold() in other_tokens:
            raise SystemExit(f"[ERROR] 家族名 {target_key!r} 与已有自定义家族 {other_k!r} 的别名冲突。")
        for a in valid_aliases:
            if a.casefold() in other_tokens:
                raise SystemExit(f"[ERROR] 别名 {a!r} 与已有自定义家族 {other_k!r} 冲突。")

    existing_vals = preserved_cf.get(target_key)
    if target_key in preserved_cf and isinstance(existing_vals, list) and not args.update:
        merged = [str(x).strip() for x in existing_vals if isinstance(x, str) and str(x).strip()]
        merged_cf = {nfkc_strip(x).casefold() for x in merged}
        for a in valid_aliases:
            if a.casefold() not in merged_cf:
                merged.append(a)
                merged_cf.add(a.casefold())
        preserved_cf[target_key] = merged
    else:
        preserved_cf[target_key] = valid_aliases

    raw["version"] = max(2, int(raw.get("version") or 1))
    raw["custom_families"] = preserved_cf

    if not args.dry_run:
        atomic_write_json(cfg_path, raw)

    print(json.dumps({
        "ok": True,
        "action": "ADD_FAMILY",
        "dry_run": bool(args.dry_run),
        "config_path": str(cfg_path),
        "version": raw["version"],
        "family": target_key,
        "aliases": preserved_cf[target_key],
        "custom_families": preserved_cf,
    }, ensure_ascii=False, indent=2))
    return 0


def handle_add_reviewer(args: argparse.Namespace) -> int:
    cfg_path = resolve_config_path(args.config)
    for flag_label, raw_val in (
        ("--add-reviewer", args.add_reviewer),
        ("--name", args.name),
        ("--agent", args.agent),
        ("--model", args.model),
        ("--family", args.family),
        ("--source", args.source),
        ("--uid", args.uid),
        ("--effort", args.effort),
        ("--route", args.route),
        ("--assistant", args.assistant),
    ):
        if isinstance(raw_val, str) and has_unicode_cf(raw_val):
            raise SystemExit(f"[ERROR] {flag_label} 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{raw_val!r}")

    rid = _validate_alias_or_ident_token(args.add_reviewer, "--add-reviewer <ID>", forbid_spaces=True)
    name = _validate_alias_or_ident_token(args.name, "--name <NAME>", forbid_spaces=False)
    agent = _validate_alias_or_ident_token(args.agent, "--agent <AGENT>", forbid_spaces=True)
    model = _validate_alias_or_ident_token(args.model, "--model <MODEL>", forbid_spaces=True)

    if not args.family or not nfkc_strip(args.family):
        raise SystemExit("[ERROR] --add-reviewer 需要非空 --family <FAMILY>。")

    if args.source is not None:
        _validate_alias_or_ident_token(args.source, "--source", forbid_spaces=False)

    raw = load_raw_config(cfg_path, allow_missing=True)
    custom_families = normalize_custom_families_dict(raw.get("custom_families"))
    norm_family = resolve_reviewer_family(args.family, custom_families)

    # Fail-closed model identity & consistency check against reviewer family
    model_info = inspect_model_families(model, custom_families)
    if not model_info["valid_model_str"]:
        raise SystemExit(f"[ERROR] --model {args.model!r} 命中空/UNKNOWN 保留词或占位符，拒绝写入。")
    if model_info["ambiguous"]:
        raise SystemExit(
            f"[ERROR] --model {model!r} 同时命中多个冲突模型家族 {sorted(model_info['all_families'])}，拒绝写入。"
        )
    mismatched_fams = sorted(
        f for f in model_info["all_families"] if f.casefold() != norm_family.casefold()
    )
    if mismatched_fams:
        raise SystemExit(
            f"[ERROR] --model {model!r} 命中模型家族 {mismatched_fams}，与 --family {norm_family!r} 冲突，拒绝写入。"
        )

    assistants = raw.get("assistants")
    if not isinstance(assistants, dict):
        assistants = {}
        raw["assistants"] = assistants

    existing_key = find_assistant_key(assistants, rid)
    if existing_key is not None and not args.update:
        raise SystemExit(
            f"[ERROR] 复核助手 {rid!r} 已存在（key={existing_key!r}）；如需覆盖更新请显式传 --update。"
        )

    is_updating = existing_key is not None and bool(args.update)
    existing_item = (
        dict(assistants[existing_key])
        if is_updating and isinstance(assistants.get(existing_key), dict)
        else {}
    )
    if is_updating:
        existing_pf, existing_primary_source, existing_fallbacks, migrated_v1_sources = _normalize_v1_sources(
            existing_item
        )
    else:
        existing_pf, existing_primary_source, existing_fallbacks, migrated_v1_sources = {}, None, [], False
    target_key = existing_key if existing_key is not None else rid

    clean_uid_arg = _validate_optional_str_flag(
        args.uid, "--uid", forbid_unknown=True, forbid_spaces=True
    )
    if args.uid is not None and clean_uid_arg is None:
        raise SystemExit(f"[ERROR] --uid 不能为空字符串：{args.uid!r}")
    if clean_uid_arg is not None:
        uid = clean_uid_arg
    elif is_updating and existing_item.get("uid"):
        uid = _validate_alias_or_ident_token(existing_item["uid"], "既有 uid", forbid_spaces=True)
    else:
        uid = _validate_alias_or_ident_token(f"ai-{rid}", "自动生成 uid", forbid_spaces=True)

    if args.source is not None and nfkc_strip(args.source):
        source = nfkc_strip(args.source)
    elif is_updating:
        source = existing_primary_source
    else:
        source = None

    if args.effort is not None:
        effort = _validate_optional_str_flag(args.effort, "--effort", forbid_unknown=False)
    elif is_updating:
        effort = existing_pf.get("effort")
    else:
        effort = None

    if args.route is not None:
        route = _validate_optional_str_flag(args.route, "--route", forbid_unknown=False)
    elif is_updating:
        route = existing_pf.get("route")
    else:
        route = None

    if args.assistant is not None:
        assistant_field = _validate_optional_str_flag(args.assistant, "--assistant", forbid_unknown=True)
    elif is_updating:
        assistant_field = existing_pf.get("assistant")
    else:
        assistant_field = None

    if args.use_assistant is not None:
        use_assistant_val = bool(args.use_assistant)
    elif is_updating:
        use_assistant_val = bool(existing_pf.get("use_assistant", False))
    else:
        use_assistant_val = False

    aliases: list[str] = []
    seen_al: set[str] = set()
    raw_alias_candidates: list[Any] = []
    if args.aliases is not None:
        if has_unicode_cf(args.aliases):
            raise SystemExit(f"[ERROR] --aliases 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{args.aliases!r}")
        if not args.aliases.strip():
            raise SystemExit(f"[ERROR] --aliases 不能为空或纯空白：{args.aliases!r}")
        for raw_part in args.aliases.split(","):
            if has_unicode_cf(raw_part):
                raise SystemExit(f"[ERROR] --aliases 包含零宽/不可见格式控制字符（Unicode Cf）：{raw_part!r}")
            if not raw_part.strip():
                raise SystemExit(f"[ERROR] --aliases 包含空项或纯空白项：{args.aliases!r}")
            raw_alias_candidates.append(raw_part)
    elif is_updating and existing_item.get("aliases") is not None:
        if not isinstance(existing_item.get("aliases"), list):
            raise SystemExit(f"[ERROR] 既有复核助手 {target_key!r} 的 aliases 须为字符串列表。")
        raw_alias_candidates.extend(existing_item["aliases"])
    raw_alias_candidates.extend([rid, uid, name.lower()])
    # Unified pre-write validation over the COMPLETE final aliases list (explicit, inherited, and auto-appended)
    for raw_tok in raw_alias_candidates:
        tok = _validate_alias_or_ident_token(raw_tok, "aliases", forbid_spaces=False)
        if tok.casefold() not in seen_al:
            seen_al.add(tok.casefold())
            aliases.append(tok)

    prompt_fallback: dict[str, Any] = dict(existing_pf) if is_updating else {}
    prompt_fallback.update({
        "agent": agent,
        "model": model,
        "effort": effort,
        "route": route,
        "assistant": assistant_field,
        "use_assistant": use_assistant_val,
    })
    if source is not None:
        prompt_fallback["source"] = source
    if model_info["derived_family"] is None or "family" in prompt_fallback:
        prompt_fallback["family"] = norm_family

    prompt_fallback, validated_fallbacks = _validate_reviewer_sources_for_write(
        target_key,
        norm_family,
        prompt_fallback,
        existing_fallbacks,
        custom_families,
    )

    # Preserve extra/unknown fields on existing_item (e.g. notes) during --update
    entry: dict[str, Any] = dict(existing_item) if is_updating else {}
    if migrated_v1_sources:
        entry.pop("sources", None)
    entry.update({
        "id": rid,
        "uid": uid,
        "name": name,
        "family": norm_family,
        "aliases": aliases,
        "prompt_fallback": prompt_fallback,
        "fallbacks": validated_fallbacks,
    })
    if source is not None:
        entry["source"] = source

    assistants[target_key] = entry

    default_order = raw.get("default_order")
    if not isinstance(default_order, dict):
        default_order = {"code_and_analysis": [], "prose_and_report": []}
        raw["default_order"] = default_order
    for order_key in ("code_and_analysis", "prose_and_report"):
        lst = default_order.get(order_key)
        if not isinstance(lst, list):
            lst = []
            default_order[order_key] = lst
        if not any(str(x).casefold() == target_key.casefold() for x in lst):
            lst.append(target_key)

    raw["version"] = max(2, int(raw.get("version") or 1))
    # Never overwrite raw["custom_families"] with a filtered dict (preserves empty-alias entries)

    if not args.dry_run:
        atomic_write_json(cfg_path, raw)

    print(json.dumps({
        "ok": True,
        "action": "UPDATE_REVIEWER" if existing_key is not None else "ADD_REVIEWER",
        "dry_run": bool(args.dry_run),
        "config_path": str(cfg_path),
        "version": raw["version"],
        "reviewer": entry,
    }, ensure_ascii=False, indent=2))
    return 0


def handle_add_fallback(args: argparse.Namespace) -> int:
    cfg_path = resolve_config_path(args.config)
    raw = load_raw_config(cfg_path, allow_missing=False)
    assistants = raw.get("assistants")
    if not isinstance(assistants, dict) or not assistants:
        raise SystemExit(f"[ERROR] 配置文件缺少有效 assistants 映射：{cfg_path}")

    if isinstance(args.add_fallback, str) and has_unicode_cf(args.add_fallback):
        raise SystemExit(f"[ERROR] --add-fallback 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{args.add_fallback!r}")
    rid = nfkc_strip(args.add_fallback or "")
    target_key = find_assistant_key(assistants, rid)
    if target_key is None:
        raise SystemExit(f"[ERROR] 未在配置中找到复核助手 {rid!r}。")

    for flag_label, raw_val in (
        ("--source", args.source),
        ("--agent", args.agent),
        ("--model", args.model),
        ("--family", args.family),
        ("--effort", args.effort),
        ("--route", args.route),
        ("--assistant", args.assistant),
    ):
        if isinstance(raw_val, str) and has_unicode_cf(raw_val):
            raise SystemExit(f"[ERROR] --add-fallback {flag_label} 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{raw_val!r}")

    source = _validate_alias_or_ident_token(
        args.source, "--add-fallback --source <SOURCE>", forbid_spaces=False
    )
    agent = _validate_alias_or_ident_token(
        args.agent, "--add-fallback --agent <AGENT>", forbid_spaces=True
    )
    model = _validate_alias_or_ident_token(
        args.model, "--add-fallback --model <MODEL>", forbid_spaces=True
    )

    custom_families = normalize_custom_families_dict(raw.get("custom_families"))
    item = assistants[target_key]
    if not isinstance(item, dict):
        raise SystemExit(f"[ERROR] 复核助手 {target_key!r} 配置须为 JSON 对象。")
    reviewer_fam = resolve_reviewer_family(
        str(item.get("family") or ""),
        custom_families,
        allow_unregistered_existing=True,
    )

    # Non-short-circuit model family check (rejects UNKNOWN, multi-family conflict, or reviewer mismatch)
    model_info = inspect_model_families(model, custom_families)
    if not model_info["valid_model_str"]:
        raise SystemExit(f"[ERROR] --model {args.model!r} 命中空/UNKNOWN 保留词或占位符，拒绝添加备用来源。")
    if model_info["ambiguous"]:
        raise SystemExit(
            f"[ERROR] --model {model!r} 同时命中多个冲突模型家族 {sorted(model_info['all_families'])}，拒绝添加备用来源。"
        )
    mismatched_fams = sorted(
        f for f in model_info["all_families"] if f.casefold() != reviewer_fam.casefold()
    )
    if mismatched_fams:
        raise SystemExit(
            f"[ERROR] --model {model!r} 命中家族 {mismatched_fams}，与复核助手 {target_key!r} 声明家族 {reviewer_fam!r} 冲突，拒绝添加备用来源。"
        )

    explicit_fb_fam: str | None = None
    if args.family is not None:
        explicit_fb_fam = resolve_reviewer_family(args.family, custom_families)
        if explicit_fb_fam.casefold() != reviewer_fam.casefold():
            raise SystemExit(
                f"[ERROR] --family {explicit_fb_fam!r} 与复核助手 {target_key!r} 声明家族 {reviewer_fam!r} 不一致，拒绝添加备用来源。"
            )
        if (
            model_info["derived_family"] is not None
            and explicit_fb_fam.casefold() != str(model_info["derived_family"]).casefold()
        ):
            raise SystemExit(
                f"[ERROR] --family {explicit_fb_fam!r} 与模型 {model!r} 识别家族 {model_info['derived_family']!r} 冲突。"
            )
    else:
        if model_info["derived_family"] is None:
            raise SystemExit(
                f"[ERROR] 模型 {model!r} 无法自动识别归属家族且未提供 --family；"
                f"fail-closed 拒绝写入未知家族来源。请显式传入 --family {reviewer_fam} 或先注册自定义家族。"
            )
        explicit_fb_fam = str(model_info["derived_family"])

    pf_migrated, primary_source_migrated, migrated_fallbacks, did_migrate_v1 = _normalize_v1_sources(item)
    if did_migrate_v1:
        item["prompt_fallback"] = pf_migrated
        if primary_source_migrated is not None:
            item["source"] = primary_source_migrated
        item["fallbacks"] = migrated_fallbacks
        item.pop("sources", None)

    fallbacks = item.get("fallbacks")
    if not isinstance(fallbacks, list):
        fallbacks = []
        item["fallbacks"] = fallbacks

    dup_idx: int | None = None
    for idx, existing_fb in enumerate(fallbacks):
        if isinstance(existing_fb, dict) and nfkc_strip(str(existing_fb.get("source") or "")).casefold() == source.casefold():
            dup_idx = idx
            break

    is_updating = dup_idx is not None and bool(args.update)
    if dup_idx is not None and not args.update:
        raise SystemExit(
            f"[ERROR] 复核助手 {target_key!r} 已存在 source={source!r} 的备选来源；如需更新请显式传 --update。"
        )

    existing_fb_dict = dict(fallbacks[dup_idx]) if is_updating and dup_idx is not None else {}

    if args.effort is not None:
        effort = _validate_optional_str_flag(args.effort, "--effort", forbid_unknown=False)
    elif is_updating:
        effort = existing_fb_dict.get("effort")
    else:
        effort = None

    if args.route is not None:
        route = _validate_optional_str_flag(args.route, "--route", forbid_unknown=False)
    elif is_updating:
        route = existing_fb_dict.get("route")
    else:
        route = None

    if args.assistant is not None:
        assistant_field = _validate_optional_str_flag(args.assistant, "--assistant", forbid_unknown=True)
    elif is_updating:
        assistant_field = existing_fb_dict.get("assistant")
    else:
        assistant_field = None

    if args.use_assistant is not None:
        use_assistant_val = bool(args.use_assistant)
    elif is_updating:
        use_assistant_val = bool(existing_fb_dict.get("use_assistant", False))
    else:
        use_assistant_val = False

    fb_entry: dict[str, Any] = dict(existing_fb_dict) if is_updating else {}
    fb_entry.update({
        "source": source,
        "agent": agent,
        "model": model,
        "family": explicit_fb_fam,
        "effort": effort,
        "route": route,
        "assistant": assistant_field,
        "use_assistant": use_assistant_val,
    })

    if dup_idx is not None:
        fallbacks[dup_idx] = fb_entry
        op_action = "UPDATE_FALLBACK"
    else:
        fallbacks.append(fb_entry)
        op_action = "ADD_FALLBACK"

    pf_for_check = item.get("prompt_fallback")
    if pf_for_check is None:
        pf_for_check = pf_migrated
    validated_pf, validated_fallbacks = _validate_reviewer_sources_for_write(
        target_key,
        reviewer_fam,
        pf_for_check,
        fallbacks,
        custom_families,
    )
    item["prompt_fallback"] = validated_pf
    item["fallbacks"] = validated_fallbacks

    raw["version"] = max(2, int(raw.get("version") or 1))

    if not args.dry_run:
        atomic_write_json(cfg_path, raw)

    print(json.dumps({
        "ok": True,
        "action": op_action,
        "dry_run": bool(args.dry_run),
        "config_path": str(cfg_path),
        "version": raw["version"],
        "reviewer_id": target_key,
        "fallback": fb_entry,
        "fallbacks_count": len(fallbacks),
    }, ensure_ascii=False, indent=2))
    return 0


def handle_remove_family(args: argparse.Namespace) -> int:
    cfg_path = resolve_config_path(args.config)
    if isinstance(args.remove_family, str) and has_unicode_cf(args.remove_family):
        raise SystemExit(f"[ERROR] --remove-family 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{args.remove_family!r}")
    target = nfkc_strip(args.remove_family or "")
    if not target:
        raise SystemExit("[ERROR] --remove-family <NAME> 不能为空。")

    raw = load_raw_config(cfg_path, allow_missing=False)
    preserved_cf = preserve_custom_families_raw(raw.get("custom_families"))
    matched_key: str | None = None
    for k in preserved_cf:
        if isinstance(k, str) and nfkc_strip(k).casefold() == target.casefold():
            matched_key = k
            break

    if matched_key is None:
        builtin_canon, is_exact = match_builtin_family_pattern(target)
        if builtin_canon is not None and is_exact:
            raise SystemExit(f"[ERROR] {builtin_canon!r} 是内置 14 家族之一，不支持通过 --remove-family 删除。")
        raise SystemExit(f"[ERROR] 未在 custom_families 中找到自定义家族 {target!r}。")

    # Fail-closed: refuse removal if any configured reviewer (or fallback) still references this family
    active_cf = normalize_custom_families_dict(preserved_cf)
    raw_assistants = raw.get("assistants") if isinstance(raw.get("assistants"), dict) else {}
    referencing: list[str] = []
    target_cf = nfkc_strip(matched_key).casefold()
    for akey, item in raw_assistants.items():
        if not isinstance(item, dict):
            continue
        aid = str(item.get("id") or akey)
        fam_candidates: list[str] = []
        raw_fam = str(item.get("family") or "").strip()
        if raw_fam:
            fam_candidates.append(raw_fam)
        pf = item.get("prompt_fallback")
        if isinstance(pf, dict) and isinstance(pf.get("family"), str) and pf["family"].strip():
            fam_candidates.append(pf["family"].strip())
        fbs = item.get("fallbacks")
        if isinstance(fbs, list):
            for fb in fbs:
                if isinstance(fb, dict) and isinstance(fb.get("family"), str) and fb["family"].strip():
                    fam_candidates.append(fb["family"].strip())
        used = False
        for fc in fam_candidates:
            fc_norm = nfkc_strip(fc)
            if fc_norm.casefold() == target_cf:
                used = True
                break
            p_canon, _ = resolve_v1_parenthetical_family(fc_norm, active_cf)
            if p_canon and nfkc_strip(p_canon).casefold() == target_cf:
                used = True
                break
        if used and aid not in referencing:
            referencing.append(aid)

    if referencing:
        raise SystemExit(
            f"[BLOCKED] 自定义家族 {matched_key!r} 仍被以下复核助手引用：{', '.join(referencing)}；"
            "请先移除或修改相关复核助手后再执行 --remove-family。"
        )

    removed_aliases = preserved_cf.pop(matched_key)
    raw["custom_families"] = preserved_cf

    if not args.dry_run:
        atomic_write_json(cfg_path, raw)

    print(json.dumps({
        "ok": True,
        "action": "REMOVE_FAMILY",
        "dry_run": bool(args.dry_run),
        "config_path": str(cfg_path),
        "removed_family": matched_key,
        "removed_aliases": removed_aliases,
        "custom_families": preserved_cf,
    }, ensure_ascii=False, indent=2))
    return 0


def handle_remove_reviewer(args: argparse.Namespace) -> int:
    cfg_path = resolve_config_path(args.config)
    if isinstance(args.remove_reviewer, str) and has_unicode_cf(args.remove_reviewer):
        raise SystemExit(f"[ERROR] --remove-reviewer 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{args.remove_reviewer!r}")
    rid = nfkc_strip(args.remove_reviewer or "")
    if not rid:
        raise SystemExit("[ERROR] --remove-reviewer <ID> 不能为空。")

    raw = load_raw_config(cfg_path, allow_missing=False)
    assistants = raw.get("assistants")
    if not isinstance(assistants, dict) or not assistants:
        raise SystemExit(f"[ERROR] 配置文件缺少有效 assistants 映射：{cfg_path}")

    target_key = find_assistant_key(assistants, rid)
    if target_key is None:
        raise SystemExit(f"[ERROR] 未在配置中找到复核助手 {rid!r}。")

    removed_entry = assistants.pop(target_key)
    removed_ids_cf = {target_key.casefold(), rid.casefold()}
    if isinstance(removed_entry, dict) and removed_entry.get("id"):
        removed_ids_cf.add(str(removed_entry["id"]).strip().casefold())

    default_order = raw.get("default_order")
    if isinstance(default_order, dict):
        for order_key, lst in list(default_order.items()):
            if isinstance(lst, list):
                default_order[order_key] = [
                    x for x in lst if str(x).strip().casefold() not in removed_ids_cf
                ]

    if not args.dry_run:
        atomic_write_json(cfg_path, raw)

    print(json.dumps({
        "ok": True,
        "action": "REMOVE_REVIEWER",
        "dry_run": bool(args.dry_run),
        "config_path": str(cfg_path),
        "removed_reviewer_id": target_key,
        "removed_reviewer": removed_entry,
        "default_order": raw.get("default_order"),
        "remaining_reviewers_count": len(assistants),
    }, ensure_ascii=False, indent=2))
    return 0


def handle_remove_fallback(args: argparse.Namespace) -> int:
    cfg_path = resolve_config_path(args.config)
    if isinstance(args.remove_fallback, str) and has_unicode_cf(args.remove_fallback):
        raise SystemExit(f"[ERROR] --remove-fallback 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{args.remove_fallback!r}")
    if isinstance(args.source, str) and has_unicode_cf(args.source):
        raise SystemExit(f"[ERROR] --source 禁止包含零宽/不可见格式控制字符（Unicode Cf）：{args.source!r}")
    rid = nfkc_strip(args.remove_fallback or "")
    if not rid:
        raise SystemExit("[ERROR] --remove-fallback <REVIEWER_ID> 不能为空。")

    sel = nfkc_strip(args.source or "")
    if not sel:
        raise SystemExit("[ERROR] --remove-fallback 需要同时提供 --source <SOURCE_NAME_OR_INDEX>。")

    raw = load_raw_config(cfg_path, allow_missing=False)
    assistants = raw.get("assistants")
    if not isinstance(assistants, dict) or not assistants:
        raise SystemExit(f"[ERROR] 配置文件缺少有效 assistants 映射：{cfg_path}")

    target_key = find_assistant_key(assistants, rid)
    if target_key is None:
        raise SystemExit(f"[ERROR] 未在配置中找到复核助手 {rid!r}。")

    item = assistants[target_key]
    if isinstance(item, dict):
        pf_migrated, primary_source_migrated, migrated_fallbacks, did_migrate_v1 = _normalize_v1_sources(item)
        if did_migrate_v1:
            item["prompt_fallback"] = pf_migrated
            if primary_source_migrated is not None:
                item["source"] = primary_source_migrated
            item["fallbacks"] = migrated_fallbacks
            item.pop("sources", None)
    fallbacks = item.get("fallbacks") if isinstance(item, dict) else None
    if not isinstance(fallbacks, list) or not fallbacks:
        raise SystemExit(f"[ERROR] 复核助手 {target_key!r} 未配置任何 fallbacks 备用来源。")

    matched_idx: int | None = None
    for idx, fb in enumerate(fallbacks):
        if isinstance(fb, dict) and nfkc_strip(str(fb.get("source") or "")).casefold() == sel.casefold():
            matched_idx = idx
            break

    if matched_idx is None and re.fullmatch(r"-?\d+", sel):
        idx = int(sel)
        if 0 <= idx < len(fallbacks):
            matched_idx = idx
        else:
            raise SystemExit(
                f"[ERROR] --source={sel!r} 索引超出范围（复核助手 {target_key!r} 共 {len(fallbacks)} 个备用来源）。"
            )

    if matched_idx is None:
        avail = [
            f"{i}:{fb.get('source', '')}" if isinstance(fb, dict) else str(i)
            for i, fb in enumerate(fallbacks)
        ]
        raise SystemExit(
            f"[ERROR] 复核助手 {target_key!r} 中未找到备用来源 {sel!r}（可选：{', '.join(avail)}）。"
        )

    removed_fb = fallbacks.pop(matched_idx)

    if not args.dry_run:
        atomic_write_json(cfg_path, raw)

    print(json.dumps({
        "ok": True,
        "action": "REMOVE_FALLBACK",
        "dry_run": bool(args.dry_run),
        "config_path": str(cfg_path),
        "reviewer_id": target_key,
        "removed_index": matched_idx,
        "removed_fallback": removed_fb,
        "fallbacks_count": len(fallbacks),
    }, ensure_ascii=False, indent=2))
    return 0


def _assert_not_skill_repo_target(ws: Path) -> None:
    """Fail-closed guard preventing --sync-handoff-config from writing into the skill repository or any nested subdirectory."""
    ws_expanded = ws.expanduser()
    roots_to_walk: list[Path] = [Path(os.path.abspath(str(ws_expanded)))]
    try:
        roots_to_walk.append(ws_expanded.resolve())
    except OSError:
        pass

    ancestors: list[Path] = []
    seen_dirs: set[str] = set()
    for root in roots_to_walk:
        for d in (root, *root.parents):
            norm_d = os.path.normcase(os.path.normpath(str(d)))
            if norm_d not in seen_dirs:
                seen_dirs.add(norm_d)
                ancestors.append(d)

    # Only treat script ancestors as forbidden skill-repo roots when they ACTUALLY match skill-repo markers
    # (prevents blocking `$HOME/*` workspaces when deployed to `~/.mirasim/tools/manage_reviewers.py`)
    script_skill_roots: set[str] = set()
    try:
        script_dir = Path(__file__).resolve().parent
        for sd in (script_dir, script_dir.parent, script_dir.parent.parent):
            if _is_skill_repo_marker_dir(sd):
                script_skill_roots.add(os.path.normcase(os.path.normpath(str(sd))))
    except OSError:
        pass

    reasons: list[str] = []
    for d in ancestors:
        hit = _is_skill_repo_marker_dir(d)
        if os.path.normcase(os.path.normpath(str(d))) in script_skill_roots:
            hit.append("目标路径位于本技能仓目录树内")
        if hit:
            reasons.append(f"{d}（{'；'.join(hit)}）")
            break

    if reasons:
        raise SystemExit(
            f"[BLOCKED] SKILL_REPO_TARGET_FORBIDDEN：目标目录 {ws} 位于技能仓库本体/通用核心层目录树内"
            f"（{'；'.join(reasons)}）。--sync-handoff-config 仅允许写入用户项目工作区的 handoff_config.json，"
            "严禁向技能仓本体或其任意子目录回写配置。"
        )


def handle_sync_handoff_config(args: argparse.Namespace) -> int:
    cfg_path = resolve_config_path(args.config)
    ws = Path(args.sync_handoff_config).expanduser()
    if not ws.is_dir():
        raise SystemExit(f"[ERROR] 目标工作区目录不存在：{ws}")
    _assert_not_skill_repo_target(ws)

    raw_rev = load_raw_config(cfg_path, allow_missing=False)
    src_raw_cf = raw_rev.get("custom_families")
    validated_src: dict[str, list[str]] = {}
    skipped_empty_src: list[str] = []
    if src_raw_cf is not None:
        if not isinstance(src_raw_cf, dict):
            raise SystemExit(f"[ERROR] {cfg_path} 中 custom_families 须为 JSON 对象。")
        for raw_k, raw_aliases in src_raw_cf.items():
            canon_k, k_err = validate_custom_family_name(raw_k)
            if canon_k is None:
                raise SystemExit(f"[ERROR] {cfg_path} custom_families 键 {raw_k!r} 非法：{k_err}")
            if not isinstance(raw_aliases, list):
                raise SystemExit(f"[ERROR] {cfg_path} custom_families[{canon_k!r}] 须为字符串列表。")
            if len(raw_aliases) == 0:
                skipped_empty_src.append(canon_k)
                continue
            clean_list: list[str] = []
            seen: set[str] = set()
            for raw_a in raw_aliases:
                clean_a, a_err = validate_custom_family_alias(raw_a, target_canon=canon_k)
                if clean_a is None:
                    raise SystemExit(
                        f"[ERROR] {cfg_path} custom_families[{canon_k!r}] 别名 {raw_a!r} 非法：{a_err}"
                    )
                if clean_a.casefold() not in seen:
                    seen.add(clean_a.casefold())
                    clean_list.append(clean_a)
            if not clean_list:
                raise SystemExit(f"[ERROR] {cfg_path} custom_families[{canon_k!r}] 无有效别名。")
            validated_src[canon_k] = clean_list

    ws_abs = Path(os.path.abspath(str(ws)))
    hc_path = ws_abs / "handoff_config.json"
    if hc_path.is_file():
        try:
            hc_data = json.loads(hc_path.read_bytes().decode("utf-8-sig"))
        except Exception as exc:
            raise SystemExit(f"[ERROR] 解析目标工作区 {hc_path} 失败：{exc}") from exc
        if not isinstance(hc_data, dict):
            raise SystemExit(f"[ERROR] 目标工作区 {hc_path} 顶层须为 JSON 对象。")
    else:
        hc_data = {}

    existing_hc_cf = hc_data.get("custom_families")
    if existing_hc_cf is not None and not isinstance(existing_hc_cf, dict):
        raise SystemExit(f"[ERROR] 目标工作区 {hc_path} 中 custom_families 须为 JSON 对象。")

    # Preserve pre-existing entries in target handoff_config.json (including empty alias lists)
    merged_cf: dict[str, Any] = preserve_custom_families_raw(existing_hc_cf)

    # Check source-internal cross-family alias/name collisions first
    src_owner_map: dict[str, str] = {}
    for src_k, src_aliases in validated_src.items():
        for tok in [src_k, *src_aliases]:
            tok_cf = nfkc_strip(tok).casefold()
            prev_owner = src_owner_map.get(tok_cf)
            if prev_owner is not None and prev_owner.casefold() != src_k.casefold():
                raise SystemExit(
                    f"[BLOCKED] SYNC_ALIAS_CONFLICT：源配置 {cfg_path} 存在跨自定义家族别名冲突："
                    f"{tok!r} 同时归属 {prev_owner!r} 与 {src_k!r}，拒绝同步写入。"
                )
            src_owner_map[tok_cf] = src_k

    # Build target ownership map (family names + aliases) to reject any cross-family collision fail-closed
    target_owner_map: dict[str, str] = {}
    for cur_k, cur_raw in merged_cf.items():
        if not isinstance(cur_k, str):
            continue
        cur_k_norm = nfkc_strip(cur_k)
        if not cur_k_norm:
            continue
        cur_tokens: list[str] = [cur_k_norm]
        if isinstance(cur_raw, list):
            cur_tokens.extend(
                nfkc_strip(x) for x in cur_raw if isinstance(x, str) and nfkc_strip(x)
            )
        for tok in cur_tokens:
            tok_cf = tok.casefold()
            prev_owner = target_owner_map.get(tok_cf)
            if prev_owner is not None and prev_owner.casefold() != cur_k_norm.casefold():
                raise SystemExit(
                    f"[BLOCKED] SYNC_ALIAS_CONFLICT：目标 {hc_path} 既有 custom_families 已存在跨家族冲突："
                    f"{tok!r} 同时归属 {prev_owner!r} 与 {cur_k!r}，请先人工修复后再同步。"
                )
            target_owner_map[tok_cf] = cur_k

    added_families: list[str] = []
    updated_families: list[str] = []
    for src_k, src_aliases in validated_src.items():
        match_k = None
        for cur_k in merged_cf:
            if isinstance(cur_k, str) and nfkc_strip(cur_k).casefold() == src_k.casefold():
                match_k = cur_k
                break
        target_k = match_k if match_k is not None else src_k
        target_k_cf = nfkc_strip(target_k).casefold()

        for tok in [src_k, *src_aliases]:
            tok_cf = nfkc_strip(tok).casefold()
            existing_owner = target_owner_map.get(tok_cf)
            if existing_owner is not None and nfkc_strip(existing_owner).casefold() != target_k_cf:
                raise SystemExit(
                    f"[BLOCKED] SYNC_ALIAS_CONFLICT：待同步家族 {src_k!r} 的标识/别名 {tok!r} "
                    f"已被目标 {hc_path} 的另一规范家族 {existing_owner!r} 占用，fail-closed 拒绝写入双归属配置。"
                )

        if match_k is None:
            merged_cf[src_k] = list(src_aliases)
            added_families.append(src_k)
        else:
            cur_raw = merged_cf[match_k]
            cur_list = [str(x).strip() for x in cur_raw if isinstance(x, str) and str(x).strip()] if isinstance(cur_raw, list) else []
            seen_cur = {nfkc_strip(x).casefold() for x in cur_list}
            changed_this = False
            for a in src_aliases:
                if a.casefold() not in seen_cur:
                    cur_list.append(a)
                    seen_cur.add(a.casefold())
                    changed_this = True
            if changed_this:
                merged_cf[match_k] = cur_list
                updated_families.append(match_k)

        for tok in [src_k, *src_aliases]:
            target_owner_map[nfkc_strip(tok).casefold()] = target_k

    # Preserve ALL existing keys in handoff_config.json; only update custom_families
    out_data = dict(hc_data)
    if merged_cf or "custom_families" in hc_data:
        out_data["custom_families"] = merged_cf

    verified_readback = False
    if not args.dry_run:
        atomic_write_json(hc_path, out_data)
        try:
            readback = json.loads(hc_path.read_bytes().decode("utf-8"))
        except Exception as exc:
            raise SystemExit(f"[ERROR] 写入后回读校验失败（{hc_path}）：{exc}") from exc
        if not isinstance(readback, dict) or readback.get("custom_families") != out_data.get("custom_families"):
            raise SystemExit(f"[ERROR] 写入后回读内容不一致（{hc_path}）。")
        verified_readback = True

    print(json.dumps({
        "ok": True,
        "action": "SYNC_HANDOFF_CONFIG",
        "dry_run": bool(args.dry_run),
        "verified_readback": verified_readback,
        "source_config": str(cfg_path),
        "target_workspace": str(ws_abs),
        "target_handoff_config": str(hc_path),
        "added_families": added_families,
        "updated_families": updated_families,
        "skipped_empty_source_families": skipped_empty_src,
        "custom_families": merged_cf,
        "preserved_keys": sorted(k for k in out_data.keys() if k != "custom_families"),
    }, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Manage Mirasim reviewer assistants, custom families, fallback sources, and one-way handoff_config sync."
    )
    p.add_argument("--config", default=None, help="Path to review-assistants.json (default ~/.mirasim/review-assistants.json)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="Mirasim UI CLI port (default 4970)")
    p.add_argument(
        "--mirasim-bin",
        "--mirasim-cmd",
        dest="mirasim_bin",
        default=None,
        help="Optional path to Mirasim CLI executable or mock script",
    )
    p.add_argument(
        "--catalog-path",
        default=None,
        help="Path to magpie-catalog.json (default ~/.mirasim/magpie-catalog.json)",
    )
    p.add_argument("--dry-run", action="store_true", help="Validate and preview changes without writing files")

    ops = p.add_mutually_exclusive_group(required=True)
    ops.add_argument("--discover-models", action="store_true", help="Read-only discovery from magpie-catalog.json and Mirasim CLI")
    ops.add_argument("--list-reviewers", action="store_true", help="List configured reviewers, custom families, and fallbacks")
    ops.add_argument("--add-family", metavar="NAME", default=None, help="Register a custom model family (requires --aliases)")
    ops.add_argument("--remove-family", metavar="NAME", default=None, help="Remove a registered custom model family (refused if referenced)")
    ops.add_argument("--add-reviewer", metavar="ID", default=None, help="Add or update a reviewer assistant")
    ops.add_argument("--remove-reviewer", metavar="ID", default=None, help="Remove a reviewer assistant and clean default_order")
    ops.add_argument("--add-fallback", metavar="REVIEWER_ID", default=None, help="Add or update a fallback provider source")
    ops.add_argument(
        "--remove-fallback",
        metavar="REVIEWER_ID",
        default=None,
        help="Remove a fallback provider source from a reviewer (requires --source <NAME_OR_INDEX>)",
    )
    ops.add_argument(
        "--sync-handoff-config",
        metavar="WORKSPACE_DIR",
        default=None,
        help="One-way sync custom_families into <WORKSPACE_DIR>/handoff_config.json",
    )

    # Sub-operation parameters
    p.add_argument("--agent", default=None, help="Agent ID (for --discover-models, --add-reviewer, --add-fallback)")
    p.add_argument("--name", default=None, help="Display name (for --add-reviewer)")
    p.add_argument("--family", default=None, help="Model family (built-in 14 or registered custom family; optional on --add-fallback)")
    p.add_argument("--model", default=None, help="Model ID (for --add-reviewer, --add-fallback)")
    p.add_argument("--uid", default=None, help="Assistant UID (default ai-<ID>)")
    p.add_argument("--effort", default=None, help="Reasoning effort level (e.g. high, xhigh, max)")
    p.add_argument("--source", default=None, help="Provider/source label or 0-based index (for --add-reviewer, --add-fallback, --remove-fallback)")
    p.add_argument("--aliases", default=None, help="Comma-separated aliases (for --add-family or --add-reviewer)")
    p.add_argument("--route", default=None, help="Optional routing mode")
    p.add_argument("--assistant", default=None, help="Optional Mirasim assistant name")
    p.add_argument("--use-assistant", action="store_true", default=None, help="Enable assistant flag when dispatching")
    p.add_argument("--no-use-assistant", dest="use_assistant", action="store_false", help="Disable assistant flag when updating")
    p.add_argument("--update", action="store_true", help="Allow updating an existing family/reviewer/fallback")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.discover_models:
        return handle_discover_models(args)
    if args.list_reviewers:
        return handle_list_reviewers(args)
    if args.add_family is not None:
        return handle_add_family(args)
    if args.remove_family is not None:
        return handle_remove_family(args)
    if args.add_reviewer is not None:
        return handle_add_reviewer(args)
    if args.remove_reviewer is not None:
        return handle_remove_reviewer(args)
    if args.add_fallback is not None:
        return handle_add_fallback(args)
    if args.remove_fallback is not None:
        return handle_remove_fallback(args)
    if args.sync_handoff_config is not None:
        return handle_sync_handoff_config(args)

    parser.error("未指定有效操作。")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
