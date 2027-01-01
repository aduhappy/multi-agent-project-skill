#!/usr/bin/env python3
"""Offline unit and concurrency tests for Mirasim optional extension tools.

All tests execute strictly inside ephemeral `tempfile.TemporaryDirectory` sandboxes using
an injected mock Mirasim CLI (`--mirasim-cmd`). Zero real chat posts, zero real session
windows, and zero touches to user `~/.mirasim/` state ledgers.

Compatible with both `pytest` and Python standard library `unittest`.
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

PACK_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = PACK_ROOT / "assets" / "mirasim"
CORE_ASSETS_DIR = PACK_ROOT / "assets"
TRIGGER_SCRIPT = ASSETS_DIR / "trigger_review.py"
DISPATCH_SCRIPT = ASSETS_DIR / "dispatch_executor.py"
MANAGE_REVIEWERS_SCRIPT = ASSETS_DIR / "manage_reviewers.py"
MANAGE_SESSIONS_SCRIPT = ASSETS_DIR / "manage_sessions.py"
EXAMPLE_CONFIG = ASSETS_DIR / "review-assistants.example.json"
MIRASIM_DOC = PACK_ROOT / "references" / "mirasim.md"


MOCK_CLI_CODE = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    import hashlib
    import json
    import os
    import re
    import sys
    import time
    from pathlib import Path

    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    behavior_file = Path(os.environ["MOCK_BEHAVIOR_FILE"])
    log_file = Path(os.environ["MOCK_LOG_FILE"])
    behavior = json.loads(behavior_file.read_text(encoding="utf-8"))

    args = sys.argv[1:]
    stdin_data = ""
    if "-" in args and not sys.stdin.isatty():
        try:
            stdin_data = sys.stdin.buffer.read().decode("utf-8", "replace")
        except Exception:
            stdin_data = ""

    # Log invocation with cross-process O_EXCL lock so concurrent appends never drop or interleave lines
    _log_bytes = (json.dumps({"args": args, "stdin": stdin_data}, ensure_ascii=False) + "\\n").encode("utf-8")
    _lock_path = log_file.parent / (log_file.name + ".lock")
    _lock_fd = None
    _deadline = time.monotonic() + 10.0
    while time.monotonic() < _deadline:
        try:
            _lock_fd = os.open(str(_lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(str(_lock_path)) > 15.0:
                    os.unlink(str(_lock_path))
                    continue
            except OSError:
                pass
            time.sleep(0.01)
        except OSError as _exc:
            sys.stderr.write(f"mock log lock failed: {_exc}\\n")
            raise SystemExit(99)
    if _lock_fd is None:
        sys.stderr.write("mock log lock timeout\\n")
        raise SystemExit(99)
    try:
        os.close(_lock_fd)
        with open(log_file, "ab") as fh:
            fh.write(_log_bytes)
            fh.flush()
    except OSError as _exc:
        sys.stderr.write(f"mock log append failed: {_exc}\\n")
        raise SystemExit(99)
    finally:
        try:
            os.unlink(str(_lock_path))
        except OSError:
            pass

    # Strip leading `ui-cli --port N`
    cmd = list(args)
    if cmd and cmd[0] == "ui-cli":
        cmd = cmd[1:]
    if len(cmd) >= 2 and cmd[0] == "--port":
        cmd = cmd[2:]

    if not cmd:
        sys.stderr.write("missing command\\n")
        raise SystemExit(2)

    if cmd[0] == "agents":
        if behavior.get("agents_fail"):
            sys.stderr.write("host offline\\n")
            raise SystemExit(1)
        print(json.dumps(behavior.get("agents", {
            "defaultAgent": "antigravity",
            "agents": [
                {"id": "antigravity", "installed": True},
                {"id": "claude", "installed": True},
                {"id": "codex", "installed": True},
                {"id": "pi", "installed": True},
                {"id": "echo", "installed": False},
            ],
        })))
        raise SystemExit(0)

    if cmd[0] == "catalog":
        agent = None
        if "--agent" in cmd:
            agent = cmd[cmd.index("--agent") + 1]
        cats = behavior.get("catalogs", {
            "antigravity": {
                "agent": "antigravity",
                "models": [
                    {"id": "gemini-4-neon", "label": "gemini 4 neon"},
                    {"id": "gemini-4-carbon", "label": "gemini 4 carbon"},
                ],
                "ownOnlyModels": ["gemini-4-neon"],
            },
            "claude": {
                "agent": "claude",
                "models": [
                    {"id": "claude-opus-5-5", "label": "claude opus 5.5"},
                ],
                "ownOnlyModels": [],
            },
            "pi": {
                "agent": "pi",
                "models": [
                    {"id": "pi-native:devin/swe-2.1", "label": "devin/swe-2.1"},
                    {"id": "deepseek-flash", "label": "deepseek flash"},
                ],
                "ownOnlyModels": [],
            },
        })
        if agent in cats:
            print(json.dumps(cats[agent]))
            raise SystemExit(0)
        sys.stderr.write(f"unknown agent catalog: {agent}\\n")
        raise SystemExit(1)

    if cmd[0] == "relay":
        print(json.dumps(behavior.get("relay", {
            "mode": "local",
            "enabled": False,
            "fallbackToCredit": False,
            "relayOnlyRefused": {
                "antigravity": {"now": True, "ownOnly": True, "cloudOnly": False},
                "claude": {"now": True, "ownOnly": True, "cloudOnly": False},
                "pi": {"now": True, "ownOnly": True, "cloudOnly": False},
            },
        })))
        raise SystemExit(0)

    if cmd[0] == "chat" and len(cmd) >= 2 and cmd[1] == "post":
        chat_delay = float(behavior.get("chat_delay_sec", 0))
        if chat_delay > 0:
            time.sleep(chat_delay)
        if behavior.get("chat_unavailable"):
            sys.stderr.write("chatOpen refused: unavailable\\n")
            raise SystemExit(1)
        if behavior.get("chat_hard_error"):
            sys.stderr.write("chat post error: forbidden\\n")
            raise SystemExit(1)
        is_thread = "--thread" in cmd
        seq = 202 if is_thread else 201
        print(json.dumps({"ok": True, "seq": seq, "address": f"general#{seq}"}))
        raise SystemExit(0)

    if cmd[0] == "prompt":
        delay = float(behavior.get("prompt_delay_sec", 0))
        if delay > 0:
            time.sleep(delay)
        if behavior.get("prompt_fail"):
            sys.stderr.write("prompt refused: host error\\n")
            raise SystemExit(1)
        agent = "antigravity"
        if "--agent" in cmd:
            agent = cmd[cmd.index("--agent") + 1]
        skey = behavior.get("prompt_session_key") or f"{agent}:mock-sess-{os.getpid()}-{int(time.time()*1000)%100000}"
        res = {"sessionKey": skey, "phase": "streaming", "settled": False}
        if behavior.get("prompt_interactions"):
            res["interactions"] = behavior["prompt_interactions"]
        print(json.dumps(res))
        raise SystemExit(0)

    if cmd[0] == "chat" and len(cmd) >= 3 and cmd[1] == "assistants" and cmd[2] == "list":
        if behavior.get("assistants_fail"):
            sys.stderr.write("assistants offline\\n")
            raise SystemExit(1)
        print(json.dumps(behavior.get("chat_assistants", [
            {"id": "reviewer-code", "name": "CodeReviewer", "agent": "pi"},
            {"id": "reviewer-prose", "name": "ProseReviewer", "agent": "pi"},
        ])))
        raise SystemExit(0)

    if cmd[0] == "sessions":
        sess_delay = float(behavior.get("sessions_delay_sec", 0))
        if sess_delay > 0:
            time.sleep(sess_delay)
        if behavior.get("sessions_reject_source_managed") and "--source" in cmd:
            rc_rej = int(behavior.get("sessions_reject_source_rc", 2))
            sys.stderr.write(behavior.get("sessions_reject_source_msg", "error: unknown option '--source'\\n"))
            raise SystemExit(rc_rej)
        if behavior.get("sessions_fail"):
            sys.stderr.write("no local access token\\n")
            raise SystemExit(1)
        if "sessions_raw_stdout" in behavior:
            sys.stdout.write(behavior["sessions_raw_stdout"])
            raise SystemExit(int(behavior.get("sessions_raw_rc", 0)))
        if "sessions_sequence" in behavior:
            seq_file = behavior_file.parent / "_mock_sessions_seq.txt"
            idx_seq = int(seq_file.read_text(encoding="utf-8").strip()) if seq_file.exists() else 0
            seq_list = behavior["sessions_sequence"]
            chosen = seq_list[min(idx_seq, len(seq_list) - 1)]
            seq_file.write_text(str(idx_seq + 1), encoding="utf-8")
            rows = chosen
        else:
            rows = behavior.get("sessions", [])
        if isinstance(rows, list) and "--source" in cmd:
            src_idx = cmd.index("--source")
            src_val = cmd[src_idx + 1] if src_idx + 1 < len(cmd) else ""
            if src_val == "managed":
                rows = [r for r in rows if not isinstance(r, dict) or r.get("source", "managed") == "managed"]
        print(json.dumps(rows))
        raise SystemExit(0)

    if cmd[0] == "session" and len(cmd) >= 2:
        sub = cmd[1]
        skey = cmd[cmd.index("--session") + 1] if "--session" in cmd else ""
        if sub == "delete-info":
            # Optional TOCTOU side-effect trigger during delete-info probe
            hook = behavior.get("on_delete_info_mutate")
            if isinstance(hook, dict) and hook.get("trigger_key") == skey:
                if "rewrite_card_path" in hook and "rewrite_card_text" in hook:
                    Path(hook["rewrite_card_path"]).write_text(hook["rewrite_card_text"], encoding="utf-8", newline="\\n")
                if "rewrite_ledger_path" in hook and "rewrite_ledger_text" in hook:
                    Path(hook["rewrite_ledger_path"]).write_text(hook["rewrite_ledger_text"], encoding="utf-8", newline="\\n")
                if "attach_worktree_key" in hook and "attach_worktree_path" in hook:
                    wt_file = behavior_file.parent / "_mock_dynamic_wt.json"
                    wt_obj = json.loads(wt_file.read_text(encoding="utf-8")) if wt_file.exists() else {}
                    wt_obj[hook["attach_worktree_key"]] = hook["attach_worktree_path"]
                    wt_file.write_text(json.dumps(wt_obj), encoding="utf-8")
            di_delay_map = behavior.get("delete_info_delay_by_key", {})
            di_delay = float(di_delay_map.get(skey, behavior.get("delete_info_delay_sec", 0)))
            once_timeout_keys = set(behavior.get("delete_info_timeout_once_keys", []))
            if skey in once_timeout_keys:
                marker_dir = behavior_file.parent / "_mock_di_once"
                marker_dir.mkdir(parents=True, exist_ok=True)
                marker = marker_dir / (hashlib.sha256(skey.encode("utf-8")).hexdigest()[:24] + ".seen")
                try:
                    fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.close(fd)
                    first_call = True
                except FileExistsError:
                    first_call = False
                if first_call:
                    time.sleep(float(behavior.get("delete_info_timeout_sleep_sec", 2.5)))
            if di_delay > 0:
                time.sleep(di_delay)
            custom_map = behavior.get("delete_info_by_key", {})
            if skey in custom_map:
                spec = custom_map[skey]
                rc = int(spec.get("rc", 0))
                if "raw_stdout" in spec:
                    sys.stdout.write(spec["raw_stdout"])
                elif "json" in spec:
                    sys.stdout.write(json.dumps(spec["json"], ensure_ascii=False) + "\\n")
                if "stderr" in spec:
                    sys.stderr.write(spec["stderr"])
                raise SystemExit(rc)
            fail_keys = set(behavior.get("delete_info_fail_keys", []))
            if behavior.get("delete_info_fail") or skey in fail_keys:
                sys.stderr.write(f"delete-info refused for {skey}\\n")
                raise SystemExit(1)
            wt_map = dict(behavior.get("worktree_map", {}))
            dyn_wt_file = behavior_file.parent / "_mock_dynamic_wt.json"
            if dyn_wt_file.exists():
                try:
                    wt_map.update(json.loads(dyn_wt_file.read_text(encoding="utf-8")))
                except Exception:
                    pass
            print(json.dumps({"sessionKey": skey, "worktreePath": wt_map.get(skey)}))
            raise SystemExit(0)
        if sub == "delete":
            del_hook = behavior.get("on_delete_mutate")
            if isinstance(del_hook, dict) and del_hook.get("trigger_key") == skey:
                if "rewrite_card_path" in del_hook and "rewrite_card_text" in del_hook:
                    Path(del_hook["rewrite_card_path"]).write_text(del_hook["rewrite_card_text"], encoding="utf-8", newline="\\n")
            del_delay_map = behavior.get("delete_delay_by_key", {})
            del_delay = float(del_delay_map.get(skey, behavior.get("delete_delay_sec", 0)))
            if del_delay > 0:
                time.sleep(del_delay)
            custom_del = behavior.get("delete_by_key", {})
            if skey in custom_del:
                spec = custom_del[skey]
                rc = int(spec.get("rc", 0))
                if "raw_stdout" in spec:
                    sys.stdout.write(spec["raw_stdout"])
                elif "json" in spec:
                    sys.stdout.write(json.dumps(spec["json"], ensure_ascii=False) + "\\n")
                if "stderr" in spec:
                    sys.stderr.write(spec["stderr"])
                raise SystemExit(rc)
            fail_keys = set(behavior.get("delete_fail_keys", []))
            if skey in fail_keys:
                sys.stderr.write(f"delete failed for {skey}\\n")
                raise SystemExit(1)
            print(json.dumps({
                "ok": True,
                "deleted": skey,
                "purgeNative": "--purge-native" in cmd,
                "removeWorktree": "--remove-worktree" in cmd,
            }))
            raise SystemExit(0)
        if sub == "archive":
            custom_arc = behavior.get("archive_by_key", {})
            if skey in custom_arc:
                spec = custom_arc[skey]
                rc = int(spec.get("rc", 0))
                if "raw_stdout" in spec:
                    sys.stdout.write(spec["raw_stdout"])
                elif "json" in spec:
                    sys.stdout.write(json.dumps(spec["json"], ensure_ascii=False) + "\\n")
                if "stderr" in spec:
                    sys.stderr.write(spec["stderr"])
                raise SystemExit(rc)
            print(json.dumps({"ok": True, "archived": skey}))
            raise SystemExit(0)

    sys.stderr.write(f"unsupported mock command: {cmd}\\n")
    raise SystemExit(2)
    """
)


def make_card_text(
    *,
    card_id: str = "T1",
    status: str = "🟡待复核",
    exec_line: str = "已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-04）",
    product_type: str = "分析建模（须跨模型家族独立复核）",
    override_reviewer: str | None = None,
    include_exec_prompt: bool = True,
    include_review_prompt: bool = True,
) -> str:
    lines = [
        f"# 任务卡 {card_id}：测试任务",
        "",
        f"> 产物类型：{product_type}",
    ]
    if override_reviewer:
        lines.append(f"> 指定复核助手：{override_reviewer}")
    lines.extend([
        "",
        "## 进度回写",
        "",
        f"- 状态：{status}",
        f"- 执行方：{exec_line}",
        "- 复核方：未开始",
        "- 主控：已建卡",
        "",
    ])
    if include_exec_prompt:
        lines.extend([
            "## 📋 执行方派发提示词",
            "",
            "```text",
            f"请作为【{card_id}】执行方完成测试任务。",
            "```",
            "",
        ])
    if include_review_prompt:
        lines.extend([
            "## 📋 独立复核提示词",
            "",
            "```text",
            f"请作为【{card_id}】独立复核方核验产物并输出 PASS 或 NEEDS_FIX。",
            "```",
            "",
        ])
    return "\n".join(lines)


class MirasimToolsTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.state_dir = self.tmp / "mirasim_state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.mock_cli = self.tmp / "mock_mirasim.py"
        self.mock_cli.write_text(MOCK_CLI_CODE, encoding="utf-8", newline="\n")
        self.behavior_file = self.tmp / "mock_behavior.json"
        self.log_file = self.tmp / "mock_calls.jsonl"
        self.set_behavior({})
        self.config_path = self.tmp / "review-assistants.json"
        shutil.copy2(EXAMPLE_CONFIG, self.config_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def set_behavior(self, data: dict) -> None:
        self.behavior_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def read_mock_calls(self) -> list[dict]:
        if not self.log_file.is_file():
            return []
        return [
            json.loads(line)
            for line in self.log_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def run_script(
        self,
        script: Path,
        extra_args: list[str],
        *,
        extra_env: dict[str, str] | None = None,
        clear_env: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        for k in clear_env:
            env.pop(k, None)
        env["MOCK_BEHAVIOR_FILE"] = str(self.behavior_file)
        env["MOCK_LOG_FILE"] = str(self.log_file)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, "-B", str(script), *extra_args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )

    @staticmethod
    def load_module(script_path: Path, mod_name: str):
        spec = importlib.util.spec_from_file_location(mod_name, script_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod

    @staticmethod
    def make_dir_alias(alias_path: Path, target_path: Path) -> bool:
        """Create a real directory junction (Windows) or symlink (POSIX) without admin rights."""
        try:
            if os.name == "nt":
                proc = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(alias_path), str(target_path)],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                )
                return proc.returncode == 0 and alias_path.is_dir()
            os.symlink(str(target_path), str(alias_path), target_is_directory=True)
            return alias_path.is_dir()
        except OSError:
            return False

    def make_workspace(
        self,
        *,
        multi_line: bool = False,
        check_exit_code: int = 0,
        card_id: str = "T1",
        card_text: str | None = None,
    ) -> Path:
        root = self.tmp / f"proj_{card_id}_{'multi' if multi_line else 'single'}"
        if multi_line:
            (root / "scripts").mkdir(parents=True, exist_ok=True)
            (root / "AGENTS.md").write_text("# Root Index\n", encoding="utf-8")
            ws = root / "02_line"
            script_path = root / "scripts" / "check_handoff.py"
        else:
            ws = root
            (ws / "scripts").mkdir(parents=True, exist_ok=True)
            script_path = ws / "scripts" / "check_handoff.py"

        (ws / "文档" / "任务卡").mkdir(parents=True, exist_ok=True)
        marker_file = ws / "check_handoff_ran.json"
        script_path.write_text(
            textwrap.dedent(
                f"""\
                import json, os, sys
                from pathlib import Path
                Path(os.getcwd(), "check_handoff_ran.json").write_text(
                    json.dumps({{"cwd": os.getcwd(), "argv": sys.argv[1:]}}),
                    encoding="utf-8",
                )
                print("mock check_handoff exit={check_exit_code}")
                raise SystemExit({check_exit_code})
                """
            ),
            encoding="utf-8",
            newline="\n",
        )
        text = card_text if card_text is not None else make_card_text(card_id=card_id)
        (ws / "文档" / "任务卡" / f"{card_id}_测试卡.md").write_text(text, encoding="utf-8", newline="\n")
        return ws


class TestTriggerReview(MirasimToolsTestBase):
    def test_multiline_parent_check_handoff_pass_and_fail(self) -> None:
        ws_ok = self.make_workspace(multi_line=True, check_exit_code=0, card_id="T10")
        p = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_ok),
                "--card", "T10",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--mirasim-cmd", str(self.mock_cli),
                "--dry-run",
            ],
        )
        self.assertEqual(p.returncode, 0, msg=p.stderr + p.stdout)
        data = json.loads(p.stdout)
        self.assertEqual(data["check_handoff"], "PASS")
        self.assertEqual(data["check_handoff_source"], "parent")
        ran_meta = json.loads((ws_ok / "check_handoff_ran.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(ran_meta["cwd"]).resolve(), ws_ok.resolve())
        self.assertEqual(ran_meta["argv"], ["--role", "executor", "--card", "T10"])

        # Now ensure parent check_handoff failure blocks review dispatch!
        ws_bad = self.make_workspace(multi_line=True, check_exit_code=1, card_id="T11")
        p2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_bad),
                "--card", "T11",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--mirasim-cmd", str(self.mock_cli),
                "--dry-run",
            ],
        )
        self.assertNotEqual(p2.returncode, 0)
        self.assertIn("BLOCKED", p2.stderr + p2.stdout)

    def test_multifamily_exclusion_unknown_block_and_snapshot_superset(self) -> None:
        # 1. Google+Cognition multi-family must block Cognition reviewer and pick DeepSeek
        ws = self.make_workspace(
            card_id="T12",
            card_text=make_card_text(
                card_id="T12",
                exec_line="已完成（工具：Antigravity｜模型：Gemini + SWE-2｜家族：【Google+Cognition】｜日期：2026-12-04）",
                override_reviewer="@CodeReviewer",
            ),
        )
        p_col = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T12",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--dry-run",
            ],
        )
        self.assertNotEqual(p_col.returncode, 0)
        self.assertIn("家族互斥拦阻", p_col.stderr)

        # Auto-select skips Cognition and picks DeepSeek
        ws_auto = self.make_workspace(
            card_id="T13",
            card_text=make_card_text(
                card_id="T13",
                exec_line="已完成（工具：Antigravity｜模型：Gemini + SWE-2｜家族：【Google+Cognition】｜日期：2026-12-04）",
            ),
        )
        p_auto = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_auto), "--card", "T13",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--dry-run",
            ],
        )
        self.assertEqual(p_auto.returncode, 0, msg=p_auto.stderr)
        res = json.loads(p_auto.stdout)
        self.assertEqual(set(res["effective_exec_families"]), {"Google", "Cognition"})
        self.assertEqual(res["reviewer"]["family"], "DeepSeek")

        # 2. UNKNOWN family hard block
        ws_unk = self.make_workspace(
            card_id="T14",
            card_text=make_card_text(
                card_id="T14",
                exec_line="已完成（工具：CLI｜模型：未知｜家族：【Google+UNKNOWN】｜日期：2026-12-04）",
            ),
        )
        p_unk = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_unk), "--card", "T14",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--dry-run",
            ],
        )
        self.assertNotEqual(p_unk.returncode, 0)
        self.assertIn("UNKNOWN", p_unk.stderr)

        # 3. Swarm snapshot superset check: unreported Anthropic family MUST block
        ws_snap = self.make_workspace(
            card_id="T15",
            card_text=make_card_text(
                card_id="T15",
                exec_line=(
                    "已完成（工具：Antigravity /swarm｜模型：Gemini 4 Neon｜家族：【Google】"
                    "｜Swarm快照：runs/snap.json｜日期：2026-12-04）"
                ),
            ),
        )
        (ws_snap / "runs").mkdir(parents=True, exist_ok=True)
        (ws_snap / "runs" / "snap.json").write_text(
            json.dumps({
                "captured_at": "2026-12-04T12:00:00Z",
                "card": "T15",
                "coordinator_model": "gemini-4-neon-high",
                "members": [
                    {"name": "w1", "model": "claude-opus-5-5-high", "family": "Anthropic", "state": "waiting"},
                ],
            }),
            encoding="utf-8",
        )
        p_miss = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_snap), "--card", "T15",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--dry-run",
            ],
        )
        self.assertNotEqual(p_miss.returncode, 0)
        self.assertIn("漏报家族", p_miss.stderr)

        # Now update card to declare Google+Anthropic -> superset passes!
        (ws_snap / "文档" / "任务卡" / "T15_测试卡.md").write_text(
            make_card_text(
                card_id="T15",
                exec_line=(
                    "已完成（工具：Antigravity /swarm｜模型：Gemini + Claude｜家族：【Google+Anthropic】"
                    "｜Swarm快照：runs/snap.json｜日期：2026-12-04）"
                ),
            ),
            encoding="utf-8",
            newline="\n",
        )
        p_sup = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_snap), "--card", "T15",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--dry-run",
            ],
        )
        self.assertEqual(p_sup.returncode, 0, msg=p_sup.stderr)
        sup_data = json.loads(p_sup.stdout)
        self.assertTrue(sup_data["snapshot"]["verified"])
        self.assertEqual(set(sup_data["effective_exec_families"]), {"Google", "Anthropic"})

    def test_dual_track_mode_a_and_fallback_to_mode_b(self) -> None:
        ws = self.make_workspace(card_id="T16")
        state_path = self.state_dir / "review_state.json"

        # Mode A healthy: posts root + threaded mention
        p1 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T16",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p1.returncode, 0, msg=p1.stderr + p1.stdout)
        d1 = json.loads(p1.stdout)
        self.assertEqual(d1["delivery_mode"], "chat")
        self.assertEqual(d1["thread"], 201)

        # Idempotent second run -> ALREADY_TRIGGERED
        p_dup = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T16",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_dup.returncode, 0)
        self.assertEqual(json.loads(p_dup.stdout)["action"], "ALREADY_TRIGGERED")

        # Now simulate chatOpen refused: unavailable -> --mode auto seamlessly falls back to Mode B prompt!
        self.set_behavior({"chat_unavailable": True, "prompt_session_key": "pi:cold-review-999"})
        p_fb = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T16",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--mirasim-cmd", str(self.mock_cli),
                "--mode", "auto",
                "--force",
            ],
        )
        self.assertEqual(p_fb.returncode, 0, msg=p_fb.stderr + p_fb.stdout)
        d_fb = json.loads(p_fb.stdout)
        self.assertEqual(d_fb["delivery_mode"], "prompt")
        self.assertEqual(d_fb["fallback_from"], "chat")
        self.assertEqual(d_fb["sessionKey"], "pi:cold-review-999")

        # Strict --mode chat does NOT fallback on chatOpen refused: unavailable
        p_strict = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T16",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--mirasim-cmd", str(self.mock_cli),
                "--mode", "chat",
                "--force",
            ],
        )
        self.assertNotEqual(p_strict.returncode, 0)

    def test_missing_external_config_fails_cleanly(self) -> None:
        ws = self.make_workspace(card_id="T17")
        p = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T17",
                "--config", str(self.tmp / "nonexistent.json"),
                "--dry-run",
            ],
        )
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("review-assistants.example.json", p.stderr)

    def test_prose_autoselect_flat_prompt_direct_and_swarm_missing_snapshot(self) -> None:
        # 1. Prose product type auto-selects DeepSeek reviewer (reviewer-prose)
        ws_prose = self.make_workspace(
            card_id="T18",
            card_text=make_card_text(
                card_id="T18",
                product_type="纯文本论文汇报（须跨模型家族独立复核）",
            ),
        )
        p_prose = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_prose), "--card", "T18",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--mirasim-cmd", str(self.mock_cli),
                "--mode", "prompt",
            ],
        )
        self.assertEqual(p_prose.returncode, 0, msg=p_prose.stderr)
        dp = json.loads(p_prose.stdout)
        self.assertEqual(dp["reviewer"]["family"], "DeepSeek")
        self.assertEqual(dp["delivery_mode"], "prompt")
        self.assertIn("sessionKey", dp)

        # 2. --flat posts directly without thread root
        ws_flat = self.make_workspace(card_id="T18b")
        p_flat = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_flat), "--card", "T18b",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--mirasim-cmd", str(self.mock_cli),
                "--flat",
            ],
        )
        self.assertEqual(p_flat.returncode, 0, msg=p_flat.stderr)
        df = json.loads(p_flat.stdout)
        self.assertFalse(df["thread_isolated"])
        self.assertIsNone(df["thread"])

        # 3. /swarm without snapshot path must be hard-blocked
        ws_nosnap = self.make_workspace(
            card_id="T19",
            card_text=make_card_text(
                card_id="T19",
                exec_line="已完成（工具：Antigravity /swarm｜模型：Gemini + Claude｜家族：【Google+Anthropic】｜日期：2026-12-04）",
            ),
        )
        p_ns = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_nosnap), "--card", "T19",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--dry-run",
            ],
        )
        self.assertNotEqual(p_ns.returncode, 0)
        self.assertIn("未登记", p_ns.stderr)

        # 4. Snapshot containing unrecognized model must be hard-blocked as UNKNOWN
        ws_unk_snap = self.make_workspace(
            card_id="T19b",
            card_text=make_card_text(
                card_id="T19b",
                exec_line="已完成（工具：Antigravity /swarm｜模型：Gemini｜家族：【Google】｜Swarm快照：runs/bad.json｜日期：2026-12-04）",
            ),
        )
        (ws_unk_snap / "runs").mkdir(parents=True, exist_ok=True)
        (ws_unk_snap / "runs" / "bad.json").write_text(
            json.dumps({"members": [{"name": "w1", "model": "mystery-unmapped-9000"}]}),
            encoding="utf-8",
        )
        p_bad = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_unk_snap), "--card", "T19b",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--dry-run",
            ],
        )
        self.assertNotEqual(p_bad.returncode, 0)
        self.assertIn("UNKNOWN", p_bad.stderr)

    def test_r2_unbracketed_slash_multifamily_and_strict_status_gate(self) -> None:
        # T11: unbracketed `家族：Google/Anthropic` must NOT truncate at `/`
        cfg_data = json.loads(self.config_path.read_text(encoding="utf-8"))
        cfg_data["assistants"]["anthropic-rev"] = {
            "id": "anthropic-rev",
            "uid": "ai-anthropic-rev",
            "name": "AnthropicReviewer",
            "family": "Anthropic",
            "aliases": ["@AnthropicReviewer", "AnthropicReviewer", "claude-rev"],
            "prompt_fallback": {"agent": "claude", "model": "claude-opus-5-5", "effort": "high"},
        }
        custom_cfg = self.tmp / "review-assistants-anthropic.json"
        custom_cfg.write_text(json.dumps(cfg_data, ensure_ascii=False, indent=2), encoding="utf-8")

        ws_slash = self.make_workspace(
            card_id="T91",
            card_text=make_card_text(
                card_id="T91",
                exec_line="已完成（工具：CLI｜模型：Gemini+Claude｜家族：Google/Anthropic｜日期：2026-12-05）",
                override_reviewer="@AnthropicReviewer",
            ),
        )
        p_block = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_slash), "--card", "T91",
                "--config", str(custom_cfg),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--dry-run",
            ],
        )
        self.assertNotEqual(p_block.returncode, 0, msg="Anthropic reviewer must be blocked for Google/Anthropic")
        self.assertIn("家族互斥拦阻", p_block.stderr)

        # Also verify slash-separated date field after multi-family does not produce UNKNOWN
        ws_slash_date = self.make_workspace(
            card_id="T92",
            card_text=make_card_text(
                card_id="T92",
                exec_line="已完成（工具：CLI / 模型：Gemini+Claude / 家族：Google/Anthropic / 日期：2026-12-05）",
            ),
        )
        p_ok = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_slash_date), "--card", "T92",
                "--config", str(custom_cfg),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--dry-run",
            ],
        )
        self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr)
        d_ok = json.loads(p_ok.stdout)
        self.assertEqual(set(d_ok["effective_exec_families"]), {"Google", "Anthropic"})

        # T10: misleading yellow statuses MUST be rejected even with --skip-check
        for idx, bad_status in enumerate((
            "🟡已收口（不是待复核）",
            "🟡执行中",
            "待复核",
            "🟡",
            "🟡待复核 / ✅已收口",
        )):
            cid = f"T93{idx}"
            ws_bad = self.make_workspace(
                card_id=cid,
                card_text=make_card_text(card_id=cid, status=bad_status),
            )
            p_st = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws_bad), "--card", cid,
                    "--config", str(self.config_path),
                    "--state-path", str(self.state_dir / "review_state.json"),
                    "--skip-check",
                    "--dry-run",
                ],
            )
            self.assertNotEqual(
                p_st.returncode, 0, msg=f"Misleading status {bad_status!r} should have been rejected"
            )

        # Legitimate `🟡待复核（r2）` passes
        ws_valid = self.make_workspace(
            card_id="T93ok",
            card_text=make_card_text(card_id="T93ok", status="🟡待复核（r2）"),
        )
        p_valid = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_valid), "--card", "T93ok",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "review_state.json"),
                "--skip-check",
                "--dry-run",
            ],
        )
        self.assertEqual(p_valid.returncode, 0, msg=p_valid.stderr)

    def test_r2_concurrent_multicard_review_ledger_no_lost_records(self) -> None:
        # T12: concurrent triggers for DIFFERENT cards sharing one ledger must NOT lose any record
        state_path = self.state_dir / "concurrent_review_state.json"
        self.set_behavior({"chat_delay_sec": 0.15})

        card_ids = ["T96", "T97", "T98", "T99"]
        workspaces = {cid: self.make_workspace(card_id=cid) for cid in card_ids}

        # Plant a stale dead-PID ledger lock to verify stale recovery works under concurrency too
        stale_lock = Path(f"{state_path}.lock")
        stale_lock.write_text(
            json.dumps({
                "kind": "review_ledger",
                "pid": 999999,
                "token": "deadbeef",
                "acquired_at": (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(),
            }),
            encoding="utf-8",
        )

        def fire(cid: str) -> subprocess.CompletedProcess:
            return self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(workspaces[cid]),
                    "--card", cid,
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--mirasim-cmd", str(self.mock_cli),
                ],
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(fire, card_ids))

        fps = []
        for cid, proc in zip(card_ids, results):
            self.assertEqual(proc.returncode, 0, msg=f"{cid} failed: {proc.stderr}\n{proc.stdout}")
            fps.append(json.loads(proc.stdout)["fingerprint"])

        ledger = json.loads(state_path.read_text(encoding="utf-8"))
        triggered = ledger.get("triggered", {})
        self.assertEqual(len(triggered), len(card_ids), msg=f"Lost records in review ledger: {triggered}")
        for cid, fp in zip(card_ids, fps):
            self.assertIn(fp, triggered, msg=f"Missing {cid} ({fp}) from review ledger")
            self.assertEqual(triggered[fp]["status"], "success")
            self.assertEqual(triggered[fp]["card"], cid)
        self.assertFalse(stale_lock.exists(), msg="Ledger write lock should be released")

    def test_mcp_lock_gates_block_without_lock_or_ledger(self) -> None:
        state_path = self.state_dir / "mcp_gates_state.json"
        lock_dir = self.state_dir / "mcp_gates_locks"

        # 1. Non-yellow status blocked
        ws_non_yellow = self.make_workspace(
            card_id="TM1",
            card_text=make_card_text(card_id="TM1", status="⏳执行中"),
        )
        p1 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_non_yellow), "--card", "TM1",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p1.returncode, 0)
        self.assertIn("BLOCKED", p1.stderr)

        # 2. Same-family collision blocked
        ws_same_fam = self.make_workspace(
            card_id="TM2",
            card_text=make_card_text(
                card_id="TM2",
                exec_line="已完成（工具：CLI｜模型：Gemini+SWE-2｜家族：【Google+Cognition】｜日期：2026-12-05）",
                override_reviewer="@CodeReviewer",
            ),
        )
        p2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_same_fam), "--card", "TM2",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p2.returncode, 0)
        self.assertIn("家族互斥拦阻", p2.stderr)

        # 3. UNKNOWN family hard block
        ws_unk = self.make_workspace(
            card_id="TM3",
            card_text=make_card_text(
                card_id="TM3",
                exec_line="已完成（工具：CLI｜模型：未知｜家族：【UNKNOWN】｜日期：2026-12-05）",
            ),
        )
        p3 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_unk), "--card", "TM3",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p3.returncode, 0)
        self.assertIn("UNKNOWN", p3.stderr)

        # 4. Swarm snapshot unreported family blocked
        ws_snap = self.make_workspace(
            card_id="TM4",
            card_text=make_card_text(
                card_id="TM4",
                exec_line=(
                    "已完成（工具：Antigravity /swarm｜模型：Gemini｜家族：【Google】"
                    "｜Swarm快照：runs/snap.json｜日期：2026-12-05）"
                ),
            ),
        )
        (ws_snap / "runs").mkdir(parents=True, exist_ok=True)
        (ws_snap / "runs" / "snap.json").write_text(
            json.dumps({
                "coordinator_model": "gemini-4-neon-high",
                "members": [{"name": "w1", "model": "claude-opus-5-5-high", "family": "Anthropic"}],
            }),
            encoding="utf-8",
        )
        p4 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_snap), "--card", "TM4",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p4.returncode, 0)
        self.assertIn("漏报家族", p4.stderr)

        # 5. Missing review prompt blocked
        ws_noprompt = self.make_workspace(
            card_id="TM5",
            card_text=make_card_text(card_id="TM5", include_review_prompt=False),
        )
        p5 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_noprompt), "--card", "TM5",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p5.returncode, 0)
        self.assertIn("独立复核", p5.stderr)

        # None of the blocked calls may create a ledger or lock
        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

    def test_mcp_lock_payload_duplicate_block_commit_fail_and_status(self) -> None:
        long_prompt_body = "逐项核验要求：" + ("核验交付物数值与口径一致性；" * 260)
        card_text = make_card_text(card_id="TM10").replace(
            "请作为【TM10】独立复核方核验产物并输出 PASS 或 NEEDS_FIX。",
            long_prompt_body,
        )
        ws = self.make_workspace(card_id="TM10", card_text=card_text)
        state_path = self.state_dir / "mcp_review_state.json"
        lock_dir = self.state_dir / "mcp_review_locks"

        # 0. Dry-run preview creates no lock and no ledger
        p_dry = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TM10",
                "--mode", "mcp-lock",
                "--dry-run",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_dry.returncode, 0, msg=p_dry.stderr)
        dry_out = json.loads(p_dry.stdout)
        self.assertIn("mcp_payload_preview", dry_out)
        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

        # 1. Real mcp-lock acquires O_EXCL lock, writes pending, and outputs standard MCP payload
        p_lock = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TM10",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_lock.returncode, 0, msg=p_lock.stderr + p_lock.stdout)
        out = json.loads(p_lock.stdout)
        self.assertTrue(out["ok"])
        self.assertEqual(out["action"], "LOCKED_FOR_MCP")
        fp = out["fp"]
        client_ref = out["client_ref"]
        self.assertTrue(client_ref.startswith(f"review-TM10-{fp[:8]}-"))
        self.assertTrue(out["detached_hold"])
        self.assertEqual(out["hold_ttl_sec"], 600)
        self.assertIn("commit_hint", out)
        self.assertIn("fail_hint", out)

        lock_file = Path(out["lock_file"])
        self.assertTrue(lock_file.is_file())
        self.assertEqual(lock_file.parent.resolve(), lock_dir.resolve())
        lock_meta = json.loads(lock_file.read_text(encoding="utf-8"))
        self.assertTrue(lock_meta["detached_hold"])
        self.assertEqual(lock_meta["hold_ttl_sec"], 600)
        self.assertEqual(lock_meta["client_ref"], client_ref)
        self.assertEqual(lock_meta["fp"], fp)
        self.assertIn("hold_expires_at", lock_meta)
        self.assertIn("pid", lock_meta)

        payload = out["mcp_payload"]
        self.assertEqual(payload["action"], "call")
        self.assertEqual(payload["atom"], "prompt")
        p_args = payload["args"]
        self.assertIsNone(p_args["sessionKey"])
        self.assertEqual(p_args["clientRef"], client_ref)
        self.assertEqual(Path(p_args["workdir"]).resolve(), ws.resolve())
        self.assertEqual(p_args["agent"], "pi")
        self.assertEqual(p_args["model"], "pi-native:devin/swe-2.1")
        self.assertEqual(p_args["effort"], "max")
        self.assertIn(f"[review_ref:{client_ref}]", p_args["prompt"])
        # Full card review prompt must NOT be truncated in mcp-lock mode
        self.assertIn(long_prompt_body, p_args["prompt"])

        # Ledger pending record contains all required fields
        ledger = json.loads(state_path.read_text(encoding="utf-8"))
        rec = ledger["triggered"][fp]
        self.assertEqual(rec["status"], "pending")
        self.assertTrue(rec["detached_hold"])
        self.assertEqual(rec["hold_ttl_sec"], 600)
        self.assertIn("hold_expires_at", rec)
        self.assertEqual(rec["client_ref"], client_ref)
        self.assertEqual(rec["mode"], "mcp-lock")
        self.assertEqual(rec["reviewer_id"], "reviewer-code")
        self.assertEqual(rec["reviewer_family"], "Cognition")
        self.assertEqual(Path(rec["workspace"]).resolve(), ws.resolve())
        self.assertTrue(Path(rec["card_path"]).is_file())

        # 2. Duplicate mcp-lock blocked unconditionally (both without and with --force -> ALREADY_PENDING, rc=1)
        p_dup = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TM10",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p_dup.returncode, 0)
        dup_out = json.loads(p_dup.stdout)
        self.assertFalse(dup_out["ok"])
        self.assertEqual(dup_out["action"], "ALREADY_PENDING")

        p_dup_force = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TM10",
                "--mode", "mcp-lock",
                "--force",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p_dup_force.returncode, 0)
        dup_force_out = json.loads(p_dup_force.stdout)
        self.assertFalse(dup_force_out["ok"])
        self.assertEqual(dup_force_out["action"], "ALREADY_PENDING")

        # 3. --status shows pending record and active lock (without needing --config!)
        p_st = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--status", "--card", "TM10",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_st.returncode, 0, msg=p_st.stderr)
        st_out = json.loads(p_st.stdout)
        self.assertEqual(st_out["count"], 1)
        self.assertEqual(st_out["status_counts"]["pending"], 1)
        self.assertEqual(len(st_out["active_locks"]), 1)
        self.assertTrue(st_out["active_locks"][0]["detached_hold"])

        # 4. --fail transitions pending -> failure and releases lock, allowing clean retry
        p_fail = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--fail", "--fp", fp, "--error", "mcp transport reset",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_fail.returncode, 0, msg=p_fail.stderr)
        fail_out = json.loads(p_fail.stdout)
        self.assertEqual(fail_out["action"], "MARKED_FAILURE")
        self.assertTrue(fail_out["lock_removed"])
        self.assertFalse(lock_file.exists())

        # Retry without --force succeeds and preserves failure in history
        p_lock2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TM10",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_lock2.returncode, 0, msg=p_lock2.stderr)
        self.assertTrue(lock_file.is_file())

        # 5. --commit transitions pending -> success, records sessionKey/committed_at, releases lock
        p_commit = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--commit", "--fp", fp, "--session-key", "pi:cold-review-tm10",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_commit.returncode, 0, msg=p_commit.stderr)
        com_out = json.loads(p_commit.stdout)
        self.assertEqual(com_out["action"], "COMMITTED")
        self.assertEqual(com_out["sessionKey"], "pi:cold-review-tm10")
        self.assertTrue(com_out["lock_removed"])
        self.assertFalse(lock_file.exists())

        ledger_after = json.loads(state_path.read_text(encoding="utf-8"))
        rec_after = ledger_after["triggered"][fp]
        self.assertEqual(rec_after["status"], "success")
        self.assertEqual(rec_after["sessionKey"], "pi:cold-review-tm10")
        self.assertIn("committed_at", rec_after)
        self.assertGreaterEqual(len(rec_after.get("history", [])), 1)

        # Second --commit or --fail on already-success record must be rejected
        p_com_again = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--commit", "--fp", fp, "--session-key", "pi:dup",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p_com_again.returncode, 0)
        self.assertIn("BLOCKED", p_com_again.stderr)

    def test_mcp_lock_reconcile_detached_hold_three_ways_and_orphan_lock(self) -> None:
        ws1 = self.make_workspace(card_id="TM20")
        ws2 = self.make_workspace(card_id="TM21")
        state_path = self.state_dir / "mcp_rec_state.json"
        lock_dir = self.state_dir / "mcp_rec_locks"
        self.set_behavior({"sessions": []})

        # Acquire mcp-lock for TM20 and TM21
        out1 = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws1), "--card", "TM20",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        out2 = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws2), "--card", "TM21",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        fp1, ref1, lf1 = out1["fp"], out1["client_ref"], Path(out1["lock_file"])
        fp2, ref2, lf2 = out2["fp"], out2["client_ref"], Path(out2["lock_file"])

        # 1. Immediate --reconcile within hold_ttl_sec: MUST protect both pending & locks!
        p_early = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_early.returncode, 0, msg=p_early.stderr)
        rec_early = json.loads(p_early.stdout)
        outcomes_early = {x["fp"]: x["outcome"] for x in rec_early["pending_results"]}
        self.assertEqual(outcomes_early[fp1], "detached_hold_active_skipped")
        self.assertEqual(outcomes_early[fp2], "detached_hold_active_skipped")
        self.assertTrue(lf1.is_file())
        self.assertTrue(lf2.is_file())

        # Expire both detached holds in ledger
        ledger = json.loads(state_path.read_text(encoding="utf-8"))
        old_start = (datetime.now(timezone.utc) - timedelta(seconds=800)).isoformat()
        old_exp = (datetime.now(timezone.utc) - timedelta(seconds=200)).isoformat()
        for fp in (fp1, fp2):
            ledger["triggered"][fp]["started_at"] = old_start
            ledger["triggered"][fp]["ts"] = old_start
            ledger["triggered"][fp]["hold_expires_at"] = old_exp
        state_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")

        # 2. Host unreachable after TTL -> MUST keep pending & keep locks (never blind clear!)
        self.set_behavior({"sessions_fail": True})
        p_off = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile", "--fp", fp1,
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_off.returncode, 0, msg=p_off.stderr)
        rec_off = json.loads(p_off.stdout)
        self.assertEqual(rec_off["pending_results"][0]["outcome"], "host_unreachable_kept_pending")
        self.assertTrue(lf1.is_file())
        self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))["triggered"][fp1]["status"], "pending")

        # 3. After TTL + matching live session (matched strictly by client_ref) -> backfill success & remove lock
        #    Include a decoy executor session in the same workspace without ref1 to ensure no false match on fp2!
        self.set_behavior({
            "sessions": [
                {
                    "sessionKey": "antigravity:unrelated-exec-session",
                    "agent": "antigravity",
                    "workdir": str(ws2),
                    "preview": "[dispatch_ref:dispatch-TM21-decoy] TM21",
                },
                {
                    "sessionKey": "pi:recovered-review-tm20",
                    "agent": "pi",
                    "workdir": str(ws1),
                    "preview": f"[review_ref:{ref1}] TM20 independent review",
                },
            ]
        })
        # Also plant an orphan review_*.lock AND a foreign dispatch_*.lock (must NOT be touched!)
        orphan_review_lock = lock_dir / "review_deadbeef12345678.lock"
        orphan_review_lock.write_text(
            json.dumps({"kind": "review", "fp": "deadbeef12345678", "pid": 999999, "started_at": old_start}),
            encoding="utf-8",
        )
        foreign_dispatch_lock = lock_dir / "dispatch_foreign12345678.lock"
        foreign_dispatch_lock.write_text(
            json.dumps({"kind": "dispatch", "fp": "foreign12345678", "pid": 999999, "started_at": old_start}),
            encoding="utf-8",
        )

        p_rec = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile", "--lease-sec", "60",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_rec.returncode, 0, msg=p_rec.stderr)
        rec_out = json.loads(p_rec.stdout)
        by_fp = {x["fp"]: x for x in rec_out["pending_results"]}

        # fp1 matched live session -> success + lock removed
        self.assertEqual(by_fp[fp1]["outcome"], "reconciled_success")
        self.assertEqual(by_fp[fp1]["sessionKey"], "pi:recovered-review-tm20")
        self.assertFalse(lf1.exists())

        # fp2 confirmed absent (decoy session ignored) -> failure (reconciled_no_session) + lock removed
        self.assertEqual(by_fp[fp2]["outcome"], "reconciled_failure")
        self.assertEqual(by_fp[fp2]["error_code"], "reconciled_no_session")
        self.assertFalse(lf2.exists())

        # Orphan review lock reclaimed, foreign dispatch lock untouched!
        reclaimed = [x["file"] for x in rec_out["reclaimed_orphan_locks"]]
        self.assertIn("review_deadbeef12345678.lock", reclaimed)
        self.assertFalse(orphan_review_lock.exists())
        self.assertTrue(foreign_dispatch_lock.is_file())

        final_ledger = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(final_ledger["triggered"][fp1]["status"], "success")
        self.assertEqual(final_ledger["triggered"][fp1]["sessionKey"], "pi:recovered-review-tm20")
        self.assertEqual(final_ledger["triggered"][fp2]["status"], "failure")
        self.assertEqual(final_ledger["triggered"][fp2]["error_code"], "reconciled_no_session")

    def test_mcp_lock_void_redispatch_and_legacy_ledger_compat(self) -> None:
        ws = self.make_workspace(card_id="TM30")
        state_path = self.state_dir / "mcp_void_state.json"
        lock_dir = self.state_dir / "mcp_void_locks"

        # 1. Seed a legacy ledger entry WITHOUT a `status` key -> must still block duplicate trigger
        dry = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TM30",
                    "--mode", "mcp-lock", "--dry-run",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        fp = dry["fp"]
        state_path.write_text(
            json.dumps({
                "triggered": {
                    fp: {
                        "ts": "2026-12-01T00:00:00+00:00",
                        "workspace": str(ws),
                        "card": "TM30",
                        "reviewer": "reviewer-code",
                        "room": "general",
                    }
                }
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        p_legacy_dup = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TM30",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_legacy_dup.returncode, 0, msg=p_legacy_dup.stderr)
        self.assertEqual(json.loads(p_legacy_dup.stdout)["action"], "ALREADY_TRIGGERED")

        # 2. --void requires non-empty --reason
        p_void_noreason = self.run_script(
            TRIGGER_SCRIPT,
            ["--void", fp, "--state-path", str(state_path), "--lock-dir", str(lock_dir)],
        )
        self.assertNotEqual(p_void_noreason.returncode, 0)

        # 3. Valid --void preserves history and allows clean re-trigger without --force
        p_void = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--void", fp, "--reason", "re-review after card clarification",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_void.returncode, 0, msg=p_void.stderr)
        self.assertEqual(json.loads(p_void.stdout)["action"], "VOIDED")

        p_relock = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TM30",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_relock.returncode, 0, msg=p_relock.stderr)
        relock_out = json.loads(p_relock.stdout)
        self.assertEqual(relock_out["action"], "LOCKED_FOR_MCP")
        self.assertTrue(Path(relock_out["lock_file"]).is_file())

        # Voiding a pending mcp-lock record also removes its active lock file
        p_void2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--void", fp, "--reason", "cancel pending mcp-lock",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_void2.returncode, 0, msg=p_void2.stderr)
        void2_out = json.loads(p_void2.stdout)
        self.assertEqual(void2_out["action"], "VOIDED")
        self.assertIn(f"review_{fp}.lock", void2_out["removed_locks"])
        self.assertFalse(Path(relock_out["lock_file"]).exists())

        ledger_hist = json.loads(state_path.read_text(encoding="utf-8"))["triggered"][fp]
        self.assertEqual(ledger_hist["status"], "voided")
        self.assertGreaterEqual(len(ledger_hist.get("history", [])), 3)

    def test_concurrent_multicard_mcp_lock_no_lost_records_and_same_card_race(self) -> None:
        state_path = self.state_dir / "concurrent_mcp_review_state.json"
        lock_dir = self.state_dir / "concurrent_mcp_review_locks"
        card_ids = ["TM41", "TM42", "TM43", "TM44"]
        workspaces = {cid: self.make_workspace(card_id=cid) for cid in card_ids}

        def fire_card(cid: str) -> subprocess.CompletedProcess:
            return self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(workspaces[cid]),
                    "--card", cid,
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(fire_card, card_ids))

        fps = []
        for cid, proc in zip(card_ids, results):
            self.assertEqual(proc.returncode, 0, msg=f"{cid} failed: {proc.stderr}\n{proc.stdout}")
            data = json.loads(proc.stdout)
            self.assertEqual(data["action"], "LOCKED_FOR_MCP")
            self.assertTrue(Path(data["lock_file"]).is_file())
            fps.append(data["fp"])

        ledger = json.loads(state_path.read_text(encoding="utf-8"))
        triggered = ledger.get("triggered", {})
        self.assertEqual(len(triggered), len(card_ids), msg=f"Lost mcp-lock records: {triggered}")
        for cid, fp in zip(card_ids, fps):
            self.assertIn(fp, triggered)
            self.assertEqual(triggered[fp]["status"], "pending")
            self.assertTrue(triggered[fp]["detached_hold"])
            self.assertEqual(triggered[fp]["card"], cid)
        self.assertFalse(Path(f"{state_path}.lock").exists())

        # Same-card concurrent mcp-lock race: exactly 1 winner!
        ws_race = self.make_workspace(card_id="TM45")

        def fire_race(_idx: int) -> subprocess.CompletedProcess:
            return self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws_race),
                    "--card", "TM45",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            race_results = list(pool.map(fire_race, range(6)))

        winners = [r for r in race_results if r.returncode == 0 and '"LOCKED_FOR_MCP"' in r.stdout]
        self.assertEqual(len(winners), 1, msg=f"Expected exactly 1 mcp-lock winner, got {len(winners)}")

    def test_adv_1_progress_section_scoped_blocks_spoofed_status_outside_or_fenced(self) -> None:
        state_path = self.state_dir / "adv1_state.json"
        lock_dir = self.state_dir / "adv1_locks"

        # Case A: closed card with spoofed `- 状态：🟡待复核` inside earlier fenced code block & another section
        spoofed_card = textwrap.dedent(
            """\
            # 任务卡 TADV1：伪造状态对抗测试

            > 产物类型：分析建模

            ## 背景说明

            示例格式（非进度回写章节）：
            - 状态：🟡待复核
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）

            ```markdown
            ## 进度回写
            - 状态：🟡待复核
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）
            ```

            ## 进度回写

            - 状态：✅已收口
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）
            - 复核方：已通过

            ## 📋 独立复核提示词

            ```text
            请核验产物。
            ```
            """
        )
        ws1 = self.make_workspace(card_id="TADV1", card_text=spoofed_card)
        p1 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws1), "--card", "TADV1",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p1.returncode, 0, msg="Spoofed status outside ## 进度回写 MUST be blocked")
        self.assertIn("BLOCKED", p1.stderr)

        # Case B: duplicate conflicting `- 状态：` lines inside ## 进度回写 -> blocked
        dup_status_card = make_card_text(card_id="TADV2").replace(
            "- 状态：🟡待复核",
            "- 状态：🟡待复核\n- 状态：✅已收口",
        )
        ws2 = self.make_workspace(card_id="TADV2", card_text=dup_status_card)
        p2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws2), "--card", "TADV2",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p2.returncode, 0, msg="Conflicting duplicate status lines MUST be blocked")
        self.assertIn("多行", p2.stderr)

        # Case C: missing ## 进度回写 heading altogether -> blocked
        no_section_card = make_card_text(card_id="TADV3").replace("## 进度回写", "## 其他说明")
        ws3 = self.make_workspace(card_id="TADV3", card_text=no_section_card)
        p3 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws3), "--card", "TADV3",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p3.returncode, 0, msg="Missing ## 进度回写 MUST be blocked")
        self.assertIn("缺少「## 进度回写」", p3.stderr)

        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

    def test_adv_2_pending_never_overwritten_by_force_even_without_lock(self) -> None:
        ws = self.make_workspace(card_id="TADV4")
        state_path = self.state_dir / "adv2_state.json"
        lock_dir = self.state_dir / "adv2_locks"

        p1 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TADV4",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p1.returncode, 0, msg=p1.stderr)
        out1 = json.loads(p1.stdout)
        fp = out1["fp"]
        orig_ref = out1["client_ref"]
        lock_file = Path(out1["lock_file"])
        orig_ledger = json.loads(state_path.read_text(encoding="utf-8"))["triggered"][fp]
        orig_started = orig_ledger["started_at"]

        # Simulate lost/deleted lock file while ledger is still `pending`, then attack with --force
        lock_file.unlink()
        self.assertFalse(lock_file.exists())

        p_force = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TADV4",
                "--mode", "mcp-lock",
                "--force",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_force.returncode, 1, msg=f"Expected rc=1 ALREADY_PENDING, got {p_force.returncode}: {p_force.stdout} {p_force.stderr}")
        force_out = json.loads(p_force.stdout)
        self.assertFalse(force_out["ok"])
        self.assertEqual(force_out["action"], "ALREADY_PENDING")
        # Must NOT recreate lock or mutate original client_ref / started_at
        self.assertFalse(lock_file.exists())
        after_ledger = json.loads(state_path.read_text(encoding="utf-8"))["triggered"][fp]
        self.assertEqual(after_ledger["client_ref"], orig_ref)
        self.assertEqual(after_ledger["started_at"], orig_started)
        self.assertEqual(after_ledger["status"], "pending")

        # Also verify O_EXCL lock still hard-blocks when a lock exists without a pending ledger record
        ws_excl = self.make_workspace(card_id="TADV4b")
        dry_b = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws_excl), "--card", "TADV4b",
                    "--mode", "mcp-lock", "--dry-run",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        pre_lock = lock_dir / f"review_{dry_b['fp']}.lock"
        pre_lock.write_text(json.dumps({"fp": dry_b["fp"], "pid": os.getpid()}), encoding="utf-8")
        p_excl = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_excl), "--card", "TADV4b",
                "--mode", "mcp-lock",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p_excl.returncode, 0)
        self.assertIn("原子锁已存在", p_excl.stderr)

    def test_adv_3_reconcile_exact_client_ref_rejects_substring_and_wrong_workdir(self) -> None:
        ws = self.make_workspace(card_id="TADV5")
        other_ws = self.make_workspace(card_id="TADV5_OTHER")
        state_path = self.state_dir / "adv3_state.json"
        lock_dir = self.state_dir / "adv3_locks"

        out = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TADV5",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        fp = out["fp"]
        ref = out["client_ref"]

        # 1. Substring clientRef ("x"+ref+"y"), substring preview tag, and wrong-workdir exact clientRef MUST ALL BE REJECTED!
        self.set_behavior({
            "sessions": [
                {
                    "sessionKey": "pi:bad-substring-cref",
                    "agent": "pi",
                    "workdir": str(ws),
                    "clientRef": f"x{ref}y",
                    "preview": f"x{ref}y",
                },
                {
                    "sessionKey": "pi:bad-substring-tag",
                    "agent": "pi",
                    "workdir": str(ws),
                    "preview": f"[review_ref:x{ref}y] TADV5",
                },
                {
                    "sessionKey": "pi:bad-different-cref-quoting-tag",
                    "agent": "pi",
                    "workdir": str(ws),
                    "clientRef": "other-unrelated-ref",
                    "preview": f"quoting [review_ref:{ref}] in another session",
                },
                {
                    "sessionKey": "pi:bad-wrong-workdir",
                    "agent": "pi",
                    "workdir": str(other_ws),
                    "clientRef": ref,
                    "preview": f"[review_ref:{ref}] TADV5",
                },
            ]
        })
        p_rec_no = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile", "--force-reconcile", "--fp", fp,
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_rec_no.returncode, 0, msg=p_rec_no.stderr)
        rec_no = json.loads(p_rec_no.stdout)
        self.assertEqual(rec_no["pending_results"][0]["outcome"], "reconciled_failure")

        # 2. Re-acquire and verify exact structured clientRef + matching workdir succeeds!
        out2 = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TADV5",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        ref2 = out2["client_ref"]
        self.set_behavior({
            "sessions": [
                {
                    "sessionKey": "pi:exact-cref-match",
                    "agent": "pi",
                    "workdir": str(ws),
                    "clientRef": ref2,
                    "preview": "exact structured clientRef",
                },
            ]
        })
        p_rec_ok = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile", "--force-reconcile", "--fp", fp,
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_rec_ok.returncode, 0, msg=p_rec_ok.stderr)
        rec_ok = json.loads(p_rec_ok.stdout)
        self.assertEqual(rec_ok["pending_results"][0]["outcome"], "reconciled_success")
        self.assertEqual(rec_ok["pending_results"][0]["sessionKey"], "pi:exact-cref-match")

    def test_adv_4_reconcile_corrupt_ledger_fails_closed_preserves_locks(self) -> None:
        ws = self.make_workspace(card_id="TADV6")
        state_path = self.state_dir / "adv4_corrupt_state.json"
        lock_dir = self.state_dir / "adv4_corrupt_locks"

        out = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TADV6",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        lock_file = Path(out["lock_file"])
        self.assertTrue(lock_file.is_file())

        # Corrupt ledger JSON -> --reconcile MUST fail-closed (rc!=0, ok=False) and NEVER delete lock!
        state_path.write_text("{corrupt-json-not-closed", encoding="utf-8")
        p_corrupt = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_corrupt.returncode, 0)
        corrupt_out = json.loads(p_corrupt.stdout)
        self.assertFalse(corrupt_out["ok"])
        self.assertTrue(lock_file.is_file(), msg="Corrupt ledger reconcile MUST NOT delete review lock!")

        # Invalid schema (triggered is list instead of dict) -> also fail-closed and preserve lock!
        state_path.write_text(json.dumps({"triggered": []}), encoding="utf-8")
        p_schema = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_schema.returncode, 0)
        schema_out = json.loads(p_schema.stdout)
        self.assertFalse(schema_out["ok"])
        self.assertTrue(lock_file.is_file(), msg="Invalid schema reconcile MUST NOT delete review lock!")

    def test_adv_5_void_idempotent_clears_leftover_lock(self) -> None:
        ws = self.make_workspace(card_id="TADV7")
        state_path = self.state_dir / "adv5_void_state.json"
        lock_dir = self.state_dir / "adv5_void_locks"

        out = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TADV7",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        fp = out["fp"]
        lock_file = Path(out["lock_file"])

        p_v1 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--void", fp, "--reason", "first void",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_v1.returncode, 0, msg=p_v1.stderr)
        self.assertFalse(lock_file.exists())

        # Simulate crash window leaving a leftover lock file for an already-voided fp
        lock_file.write_text(
            json.dumps({"kind": "review", "fp": fp, "pid": 999999, "detached_hold": True}),
            encoding="utf-8",
        )
        self.assertTrue(lock_file.is_file())

        p_v2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--void", fp, "--reason", "idempotent void cleanup",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_v2.returncode, 0, msg=p_v2.stderr)
        v2_out = json.loads(p_v2.stdout)
        self.assertTrue(v2_out["ok"])
        self.assertEqual(v2_out["action"], "ALREADY_VOIDED")
        self.assertTrue(v2_out["lock_removed"])
        self.assertIn(lock_file.name, v2_out["removed_locks"])
        self.assertFalse(lock_file.exists())

    def test_adv_6_mock_cli_utf8_stdin_without_pythonutf8_env(self) -> None:
        ws = self.make_workspace(card_id="TADV8")
        state_path = self.state_dir / "adv6_utf8_state.json"
        env = os.environ.copy()
        env.pop("PYTHONUTF8", None)
        env.pop("PYTHONIOENCODING", None)
        env["MOCK_BEHAVIOR_FILE"] = str(self.behavior_file)
        env["MOCK_LOG_FILE"] = str(self.log_file)

        p = subprocess.run(
            [
                sys.executable, str(TRIGGER_SCRIPT),
                "--workspace", str(ws), "--card", "TADV8",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--mirasim-cmd", str(self.mock_cli),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self.assertEqual(p.returncode, 0, msg=f"UTF-8 stdin failed without PYTHONUTF8: {p.stderr}\n{p.stdout}")
        res = json.loads(p.stdout)
        self.assertEqual(res["delivery_mode"], "chat")
        calls = self.read_mock_calls()
        self.assertTrue(any("跨家族独立复核" in c.get("stdin", "") for c in calls))

    def test_adv_r2_1_nested_duplicate_progress_heading_hard_blocked(self) -> None:
        state_path = self.state_dir / "adv_r2_1_state.json"
        lock_dir = self.state_dir / "adv_r2_1_locks"

        nested_card = textwrap.dedent(
            """\
            # 任务卡 TR2A：嵌套同名进度回写对抗测试

            > 产物类型：分析建模

            ## 进度回写

            - 状态：✅已收口
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）

            ### 进度回写

            - 状态：🟡待复核
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）

            ## 📋 独立复核提示词

            ```text
            请核验产物。
            ```
            """
        )
        ws = self.make_workspace(card_id="TR2A", card_text=nested_card)
        p = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR2A",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p.returncode, 0, msg="Nested ### 进度回写 inside ## 进度回写 MUST be hard-blocked")
        self.assertIn("BLOCKED", p.stderr)
        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

    def test_adv_r2_2_empty_status_or_exec_crossline_continuation_hard_blocked(self) -> None:
        state_path = self.state_dir / "adv_r2_2_state.json"
        lock_dir = self.state_dir / "adv_r2_2_locks"

        # Case A: `- 状态：\n🟡待复核` cross-line continuation must NOT be swallowed
        empty_status_card = make_card_text(card_id="TR2B1").replace(
            "- 状态：🟡待复核",
            "- 状态：\n🟡待复核",
        )
        ws1 = self.make_workspace(card_id="TR2B1", card_text=empty_status_card)
        p1 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws1), "--card", "TR2B1",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p1.returncode, 0, msg="Empty `- 状态：` followed by newline continuation MUST be blocked")
        self.assertIn("为空", p1.stderr)

        # Case B: `- 执行方：\n已完成（...）` cross-line continuation must NOT be swallowed
        empty_exec_card = make_card_text(card_id="TR2B2").replace(
            "- 执行方：已完成",
            "- 执行方：\n已完成",
        )
        ws2 = self.make_workspace(card_id="TR2B2", card_text=empty_exec_card)
        p2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws2), "--card", "TR2B2",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p2.returncode, 0, msg="Empty `- 执行方：` followed by newline continuation MUST be blocked")
        self.assertIn("为空", p2.stderr)

        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

    def test_adv_r2_3_reconcile_whitespace_client_ref_rejected_and_ambiguous_kept_pending(self) -> None:
        ws = self.make_workspace(card_id="TR2C")
        state_path = self.state_dir / "adv_r2_3_state.json"
        lock_dir = self.state_dir / "adv_r2_3_locks"

        out = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TR2C",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        fp = out["fp"]
        ref = out["client_ref"]
        lock_file = Path(out["lock_file"])

        # 1. Leading/trailing whitespace in structured `clientRef` MUST NOT match (even if preview has exact tag!)
        self.set_behavior({
            "sessions": [
                {
                    "sessionKey": "pi:leading-space-cref",
                    "agent": "pi",
                    "workdir": str(ws),
                    "clientRef": f" {ref}",
                    "preview": f"[review_ref:{ref}] TR2C",
                },
                {
                    "sessionKey": "pi:trailing-space-cref",
                    "agent": "pi",
                    "workdir": str(ws),
                    "clientRef": f"{ref} ",
                    "preview": f"[review_ref:{ref}] TR2C",
                },
            ]
        })
        p_ws = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile", "--force-reconcile", "--fp", fp,
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_ws.returncode, 0, msg=p_ws.stderr)
        rec_ws = json.loads(p_ws.stdout)
        self.assertEqual(
            rec_ws["pending_results"][0]["outcome"],
            "reconciled_failure",
            msg="Whitespace-padded structured clientRef must NEVER match!",
        )

        # 2. Re-acquire and verify >1 exact live session matches -> ambiguous_live_sessions (keeps pending & lock!)
        out2 = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TR2C",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        ref2 = out2["client_ref"]
        self.set_behavior({
            "sessions": [
                {
                    "sessionKey": "pi:exact-match-1",
                    "agent": "pi",
                    "workdir": str(ws),
                    "clientRef": ref2,
                },
                {
                    "sessionKey": "pi:exact-match-2",
                    "agent": "pi",
                    "workdir": str(ws),
                    "clientRef": ref2,
                },
            ]
        })
        p_amb = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile", "--force-reconcile", "--fp", fp,
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_amb.returncode, 0, msg=p_amb.stderr)
        rec_amb = json.loads(p_amb.stdout)
        self.assertEqual(rec_amb["pending_results"][0]["outcome"], "ambiguous_live_sessions")
        self.assertEqual(
            set(rec_amb["pending_results"][0]["matched_session_keys"]),
            {"pi:exact-match-1", "pi:exact-match-2"},
        )
        self.assertTrue(lock_file.is_file(), msg="Ambiguous live sessions must keep lock!")
        self.assertEqual(
            json.loads(state_path.read_text(encoding="utf-8"))["triggered"][fp]["status"],
            "pending",
        )

    def test_adv_r2_4_missing_ledger_preserves_active_detached_hold_lock_fail_closed(self) -> None:
        ws = self.make_workspace(card_id="TR2D")
        state_path = self.state_dir / "adv_r2_4_missing_state.json"
        lock_dir = self.state_dir / "adv_r2_4_missing_locks"

        out = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TR2D",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        fp = out["fp"]
        lock_file = Path(out["lock_file"])
        self.assertTrue(lock_file.is_file())
        self.assertTrue(state_path.is_file())

        # Delete the ledger file completely while the detached_hold lock is still within hold_ttl_sec!
        state_path.unlink()
        self.assertFalse(state_path.exists())

        p_rec = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_rec.returncode, 0, msg=p_rec.stderr)
        rec_out = json.loads(p_rec.stdout)
        self.assertTrue(rec_out.get("ledger_missing_indeterminate"))
        self.assertEqual(rec_out["reclaimed_orphan_locks"], [])
        self.assertTrue(lock_file.is_file(), msg="Active detached_hold lock MUST survive missing-ledger reconcile!")
        kept_reasons = {x["file"]: x.get("reason") for x in rec_out["active_locks_kept"]}
        self.assertEqual(kept_reasons.get(lock_file.name), "INDETERMINATE_LEDGER_STATE")

        # Also verify a corrupt/unparseable review_*.lock is preserved fail-closed when ledger is missing
        corrupt_lock = lock_dir / "review_corruptmeta123456.lock"
        corrupt_lock.write_text("{not-json", encoding="utf-8")
        p_rec2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile",
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_rec2.returncode, 0, msg=p_rec2.stderr)
        self.assertTrue(corrupt_lock.is_file(), msg="Unparseable lock with missing ledger must be kept fail-closed!")

        # Once hold_expires_at has genuinely expired, --reconcile MAY reclaim the expired detached lock
        meta = json.loads(lock_file.read_text(encoding="utf-8"))
        meta["started_at"] = (datetime.now(timezone.utc) - timedelta(seconds=800)).isoformat()
        meta["hold_expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=200)).isoformat()
        lock_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        p_rec3 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile", "--fp", fp,
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_rec3.returncode, 0, msg=p_rec3.stderr)
        rec3 = json.loads(p_rec3.stdout)
        self.assertIn(lock_file.name, [x["file"] for x in rec3["reclaimed_orphan_locks"]])
        self.assertFalse(lock_file.exists())

    def test_adv_r3_1_html_comment_variant_a_hidden_heading_hard_blocked(self) -> None:
        state_path = self.state_dir / "adv_r3_1_state.json"
        lock_dir = self.state_dir / "adv_r3_1_locks"

        # Variant A: `<!--\n## 进度回写\n-->` hides the heading; bare fields outside comment must NOT pass!
        variant_a_card = textwrap.dedent(
            """\
            # 任务卡 TR3A：HTML 注释隐藏标题对抗测试

            > 产物类型：分析建模

            <!--
            ## 进度回写
            -->

            - 状态：🟡待复核
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）

            ## 📋 独立复核提示词

            ```text
            请核验产物。
            ```
            """
        )
        ws = self.make_workspace(card_id="TR3A", card_text=variant_a_card)
        p = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR3A",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p.returncode, 0, msg="HTML-commented ## 进度回写 MUST NOT authorize dispatch")
        self.assertIn("缺少「## 进度回写」", p.stderr)
        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

    def test_adv_r3_2_html_comment_variant_b_cross_section_hidden_fields_hard_blocked(self) -> None:
        state_path = self.state_dir / "adv_r3_2_state.json"
        lock_dir = self.state_dir / "adv_r3_2_locks"

        # Variant B: visible `## 进度回写`, but `<!--` opens before fields and closes AFTER next `## ` heading!
        variant_b_card = textwrap.dedent(
            """\
            # 任务卡 TR3B：HTML 注释跨章节隐藏字段对抗测试

            > 产物类型：分析建模

            ## 进度回写

            <!--
            - 状态：🟡待复核
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）

            ## 📋 执行方派发提示词
            -->

            ## 📋 独立复核提示词

            ```text
            请核验产物。
            ```
            """
        )
        ws = self.make_workspace(card_id="TR3B", card_text=variant_b_card)
        p = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR3B",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p.returncode, 0, msg="Cross-section HTML-commented fields MUST NOT authorize dispatch")
        self.assertIn("BLOCKED", p.stderr)
        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

    def test_adv_r3_3_html_comment_fake_duplicate_heading_does_not_break_valid_card(self) -> None:
        state_path = self.state_dir / "adv_r3_3_state.json"
        lock_dir = self.state_dir / "adv_r3_3_locks"

        # Fake duplicate `## 进度回写` and fake `> 指定复核助手：` inside HTML comment must be ignored cleanly
        valid_with_comment = textwrap.dedent(
            """\
            # 任务卡 TR3C：注释内假重复标题不误伤合法卡

            > 产物类型：分析建模
            <!--
            > 指定复核助手：@NonExistentFakeReviewer
            ## 进度回写
            - 状态：✅已收口
            -->

            ## 进度回写

            - 状态：🟡待复核
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）

            ## 📋 独立复核提示词

            ```text
            请作为【TR3C】独立复核方核验产物（<!-- 提示词内注释样例应原样保留 -->）。
            ```
            """
        )
        ws = self.make_workspace(card_id="TR3C", card_text=valid_with_comment)
        p = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR3C",
                "--mode", "mcp-lock", "--dry-run", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p.returncode, 0, msg=f"Valid card with commented duplicate heading should pass: {p.stderr}")
        out = json.loads(p.stdout)
        self.assertIn("<!-- 提示词内注释样例应原样保留 -->", out["mcp_payload_preview"]["args"]["prompt"])

    def test_adv_r3_4_fenced_html_comment_example_does_not_swallow_following_section(self) -> None:
        state_path = self.state_dir / "adv_r3_4_state.json"
        lock_dir = self.state_dir / "adv_r3_4_locks"

        # Fenced code block containing an unclosed `<!--` example must NOT swallow the real `## 进度回写` below!
        fenced_comment_card = textwrap.dedent(
            """\
            # 任务卡 TR3D：围栏内 HTML 注释样例测试

            > 产物类型：分析建模

            ## 说明

            ```html
            <!-- unclosed example comment inside fenced code block
            ## 进度回写
            - 状态：✅已收口
            ```

            ## 进度回写

            - 状态：🟡待复核
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）

            ## 📋 独立复核提示词

            ```text
            请核验 TR3D 产物。
            ```
            """
        )
        ws = self.make_workspace(card_id="TR3D", card_text=fenced_comment_card)
        p = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR3D",
                "--mode", "mcp-lock", "--dry-run", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p.returncode, 0, msg=f"Fenced `<!--` must NOT swallow subsequent valid section: {p.stderr}")

    def test_adv_r3_5_unclosed_html_comment_to_eof_and_dual_preview_ambiguity_and_abnormal_lock(self) -> None:
        state_path = self.state_dir / "adv_r3_5_state.json"
        lock_dir = self.state_dir / "adv_r3_5_locks"

        # 1. Unclosed `<!--` running to EOF must NEVER fail-open
        unclosed_card = textwrap.dedent(
            """\
            # 任务卡 TR3E：未闭合 HTML 注释测试

            > 产物类型：分析建模

            ## 进度回写

            <!-- unclosed comment starts here
            - 状态：🟡待复核
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）

            ## 📋 独立复核提示词

            ```text
            请核验 TR3E。
            ```
            """
        )
        ws_unclosed = self.make_workspace(card_id="TR3E", card_text=unclosed_card)
        p_unclosed = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_unclosed), "--card", "TR3E",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p_unclosed.returncode, 0, msg="Unclosed `<!--` to EOF MUST NOT fail-open")
        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

        # 2. Commented-out `## 📋 独立复核提示词` must be rejected by Gate 3
        commented_prompt_card = textwrap.dedent(
            """\
            # 任务卡 TR3E2：注释隐藏复核提示词测试

            > 产物类型：分析建模

            ## 进度回写

            - 状态：🟡待复核
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）

            <!--
            ## 📋 独立复核提示词

            ```text
            隐藏的复核提示词
            ```
            -->
            """
        )
        ws_cp = self.make_workspace(card_id="TR3E2", card_text=commented_prompt_card)
        p_cp = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_cp), "--card", "TR3E2",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p_cp.returncode, 0, msg="HTML-commented review prompt heading MUST be blocked")
        self.assertIn("独立复核", p_cp.stderr)

        # 3. Dual preview exact `[review_ref:<ref>]` hits -> ambiguous_live_sessions (keeps pending & lock!)
        ws_amb = self.make_workspace(card_id="TR3F")
        out_amb = json.loads(
            self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws_amb), "--card", "TR3F",
                    "--mode", "mcp-lock",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            ).stdout
        )
        fp_amb = out_amb["fp"]
        ref_amb = out_amb["client_ref"]
        lf_amb = Path(out_amb["lock_file"])
        self.set_behavior({
            "sessions": [
                {
                    "sessionKey": "pi:preview-exact-1",
                    "agent": "pi",
                    "workdir": str(ws_amb),
                    "preview": f"[review_ref:{ref_amb}] first preview hit",
                },
                {
                    "sessionKey": "pi:preview-exact-2",
                    "agent": "pi",
                    "workdir": str(ws_amb),
                    "preview": f"[review_ref:{ref_amb}] second preview hit",
                },
            ]
        })
        p_amb = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile", "--force-reconcile", "--fp", fp_amb,
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_amb.returncode, 0, msg=p_amb.stderr)
        amb_res = json.loads(p_amb.stdout)
        self.assertEqual(amb_res["pending_results"][0]["outcome"], "ambiguous_live_sessions")
        self.assertEqual(
            set(amb_res["pending_results"][0]["matched_session_keys"]),
            {"pi:preview-exact-1", "pi:preview-exact-2"},
        )
        self.assertTrue(lf_amb.is_file())

        # 4. Abnormal lock metadata (invalid detached_hold type / fp mismatch) with missing ledger -> fail-closed kept!
        missing_state = self.state_dir / "adv_r3_5_missing_ledger.json"
        abn_lock_dir = self.state_dir / "adv_r3_5_abn_locks"
        abn_lock_dir.mkdir(parents=True, exist_ok=True)
        bad_type_lock = abn_lock_dir / "review_abcd1234abcd1234.lock"
        bad_type_lock.write_text(
            json.dumps({
                "kind": "review",
                "fp": "abcd1234abcd1234",
                "pid": 999999,
                "detached_hold": "yes",  # invalid non-bool type
                "started_at": datetime.now(timezone.utc).isoformat(),
            }),
            encoding="utf-8",
        )
        fp_mismatch_lock = abn_lock_dir / "review_1111222233334444.lock"
        fp_mismatch_lock.write_text(
            json.dumps({
                "kind": "review",
                "fp": "9999888877776666",  # mismatches filename fp
                "pid": 999999,
                "detached_hold": False,
                "started_at": datetime.now(timezone.utc).isoformat(),
            }),
            encoding="utf-8",
        )
        p_abn = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile",
                "--state-path", str(missing_state),
                "--lock-dir", str(abn_lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_abn.returncode, 0, msg=p_abn.stderr)
        abn_out = json.loads(p_abn.stdout)
        self.assertTrue(abn_out.get("ledger_missing_indeterminate"))
        self.assertEqual(abn_out["reclaimed_orphan_locks"], [])
        self.assertTrue(bad_type_lock.is_file(), msg="Lock with invalid detached_hold type must be kept fail-closed!")
        self.assertTrue(fp_mismatch_lock.is_file(), msg="Lock with fp filename mismatch must be kept fail-closed!")

    def test_adv_r4_1_escaped_backtick_cannot_bypass_html_comment_lexing(self) -> None:
        state_path = self.state_dir / "adv_r4_1_state.json"
        lock_dir = self.state_dir / "adv_r4_1_locks"

        # TE06: `\`<!--`` — backslash-escaped backtick is literal, so `<!--` opens an HTML comment!
        te06_card = (
            "# 任务卡 TR4A：转义反引号绕过注释测试\n\n"
            "> 产物类型：分析建模\n\n"
            "## 进度回写\n\n"
            "\\`<!--`\n"
            "- 状态：🟡待复核\n"
            "- 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）\n"
            "-->\n\n"
            "## 📋 独立复核提示词\n\n"
            "```text\n请核验 TR4A。\n```\n"
        )
        ws = self.make_workspace(card_id="TR4A", card_text=te06_card)
        p = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR4A",
                "--mode", "mcp-lock", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
            ],
        )
        self.assertNotEqual(p.returncode, 0, msg="Escaped backtick before `<!--` MUST NOT bypass comment lexing")
        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

    def test_adv_r4_2_overindented_fence_close_cannot_expose_code_payload(self) -> None:
        state_path = self.state_dir / "adv_r4_2_state.json"
        lock_dir = self.state_dir / "adv_r4_2_locks"

        # TE07 (backtick) & TE08 (tilde): 4-space indented closing fence is NOT a valid CommonMark fence close!
        for cid, fence in (("TR4B1", "```"), ("TR4B2", "~~~")):
            attack_card = (
                f"# 任务卡 {cid}：四空格伪闭合围栏测试\n\n"
                "> 产物类型：分析建模\n\n"
                "## 进度回写\n\n"
                f"{fence}markdown\n"
                f"    {fence}\n"
                "- 状态：🟡待复核\n"
                "- 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）\n\n"
                "## 📋 独立复核提示词\n\n"
                "```text\n请核验。\n```\n"
            )
            ws = self.make_workspace(card_id=cid, card_text=attack_card)
            p = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", cid,
                    "--mode", "mcp-lock", "--skip-check",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            )
            self.assertNotEqual(p.returncode, 0, msg=f"4-space indented {fence} close MUST NOT exit fence ({cid})")
        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

    def test_adv_r4_3_type1_html_block_script_cannot_authorize_dispatch(self) -> None:
        state_path = self.state_dir / "adv_r4_3_state.json"
        lock_dir = self.state_dir / "adv_r4_3_locks"

        # TE09: CommonMark type-1 raw HTML block (`<script>...</script>`) hiding fake `## 进度回写`
        for cid, tag in (("TR4C1", "script"), ("TR4C2", "style"), ("TR4C3", "pre"), ("TR4C4", "textarea")):
            attack_card = (
                f"# 任务卡 {cid}：type-1 HTML 块伪造章节测试\n\n"
                "> 产物类型：分析建模\n\n"
                f"<{tag}>\n"
                "## 进度回写\n\n"
                "- 状态：🟡待复核\n"
                "- 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-06）\n"
                f"</{tag}>\n\n"
                "## 📋 独立复核提示词\n\n"
                "```text\n请核验。\n```\n"
            )
            ws = self.make_workspace(card_id=cid, card_text=attack_card)
            p = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", cid,
                    "--mode", "mcp-lock", "--skip-check",
                    "--config", str(self.config_path),
                    "--state-path", str(state_path),
                    "--lock-dir", str(lock_dir),
                ],
            )
            self.assertNotEqual(p.returncode, 0, msg=f"<{tag}> block fake progress section MUST be hard-blocked ({cid})")
        self.assertFalse(state_path.exists())
        self.assertFalse(lock_dir.exists())

    def test_adv_r4_4_lock_meta_invalid_started_at_or_pid_kept_fail_closed(self) -> None:
        missing_state = self.state_dir / "adv_r4_4_missing_state.json"
        lock_dir = self.state_dir / "adv_r4_4_locks"
        lock_dir.mkdir(parents=True, exist_ok=True)

        bad_started_lock = lock_dir / "review_aa07aa07aa07aa07.lock"
        bad_started_lock.write_text(
            json.dumps({
                "kind": "review",
                "fp": "aa07aa07aa07aa07",
                "pid": 999999,
                "detached_hold": True,
                "hold_ttl_sec": 600,
                "started_at": 12345,  # invalid non-string started_at!
            }),
            encoding="utf-8",
        )
        # Backdate file mtime by 2 hours to prove reconcile does NOT fall back to mtime and delete it!
        old_epoch = time.time() - 7200
        os.utime(bad_started_lock, (old_epoch, old_epoch))

        bad_pid_lock = lock_dir / "review_bb08bb08bb08bb08.lock"
        bad_pid_lock.write_text(
            json.dumps({
                "kind": "review",
                "fp": "bb08bb08bb08bb08",
                "pid": True,  # invalid bool pid!
                "detached_hold": False,
                "started_at": (datetime.now(timezone.utc) - timedelta(seconds=900)).isoformat(),
            }),
            encoding="utf-8",
        )

        p = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile",
                "--state-path", str(missing_state),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        out = json.loads(p.stdout)
        self.assertTrue(out.get("ledger_missing_indeterminate"))
        self.assertEqual(out["reclaimed_orphan_locks"], [])
        self.assertTrue(bad_started_lock.is_file(), msg="Lock with started_at=12345 must NOT fall back to mtime & delete!")
        self.assertTrue(bad_pid_lock.is_file(), msg="Lock with invalid pid type must be kept fail-closed!")

    def test_v060_v1_compat_14_builtin_and_custom_families_workspace_merge(self) -> None:
        # 1. Legacy v1 config (no version, no custom_families, no source, no fallbacks) 100% compatible
        v1_cfg = self.tmp / "review-assistants-v1.json"
        v1_cfg.write_text(json.dumps({
            "default_port": 4970,
            "default_room": "general",
            "default_order": {
                "code_and_analysis": ["reviewer-code", "reviewer-prose"],
                "prose_and_report": ["reviewer-prose", "reviewer-code"],
            },
            "assistants": {
                "reviewer-code": {
                    "id": "reviewer-code",
                    "uid": "ai-reviewer-code",
                    "name": "CodeReviewer",
                    "family": "Cognition",
                    "aliases": ["@CodeReviewer", "reviewer-code"],
                    "prompt_fallback": {"agent": "pi", "model": "pi-native:devin/swe-2.1", "effort": "max"},
                },
                "reviewer-prose": {
                    "id": "reviewer-prose",
                    "uid": "ai-reviewer-prose",
                    "name": "ProseReviewer",
                    "family": "DeepSeek",
                    "aliases": ["@ProseReviewer", "reviewer-prose"],
                    "prompt_fallback": {"agent": "pi", "model": "deepseek-flash", "effort": "high"},
                },
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        ws_v1 = self.make_workspace(card_id="TV1")
        p_v1 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_v1), "--card", "TV1",
                "--config", str(v1_cfg),
                "--state-path", str(self.state_dir / "v1_state.json"),
                "--dry-run",
            ],
        )
        self.assertEqual(p_v1.returncode, 0, msg=p_v1.stderr)
        self.assertEqual(json.loads(p_v1.stdout)["reviewer"]["id"], "reviewer-code")

        # 2. All 5 newly added built-in families (MiniMax/Xiaomi/Mistral/Meta/Cohere) recognized
        for idx, (model_str, expected_fam) in enumerate((
            ("MiniMax-M4", "MiniMax"),
            ("MiMo-V2", "Xiaomi"),
            ("Mistral-Large", "Mistral"),
            ("Meta-Llama-4", "Meta"),
            ("Command-R-Plus", "Cohere"),
        )):
            cid = f"TB{idx}"
            ws_b = self.make_workspace(
                card_id=cid,
                card_text=make_card_text(
                    card_id=cid,
                    exec_line=f"已完成（工具：CLI｜模型：{model_str}｜家族：【{expected_fam}】｜日期：2026-12-27）",
                ),
            )
            p_b = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws_b), "--card", cid,
                    "--config", str(self.config_path),
                    "--state-path", str(self.state_dir / "builtin14_state.json"),
                    "--dry-run",
                ],
            )
            self.assertEqual(p_b.returncode, 0, msg=f"{expected_fam} failed: {p_b.stderr}")
            self.assertEqual(json.loads(p_b.stdout)["effective_exec_families"], [expected_fam])

        # 3. Custom families from v2 config + workspace handoff_config.json merged & mutually excluded
        v2_cfg_data = json.loads(self.config_path.read_text(encoding="utf-8"))
        v2_cfg_data["assistants"]["reviewer-local"] = {
            "id": "reviewer-local",
            "uid": "ai-reviewer-local",
            "name": "LocalLabReviewer",
            "family": "LocalLab",
            "source": "local-vllm",
            "aliases": ["@LocalLabReviewer", "reviewer-local"],
            "prompt_fallback": {"source": "local-vllm", "agent": "pi", "model": "locallab-70b", "effort": "high"},
            "fallbacks": [],
        }
        v2_cfg = self.tmp / "review-assistants-v2-local.json"
        v2_cfg.write_text(json.dumps(v2_cfg_data, ensure_ascii=False, indent=2), encoding="utf-8")

        ws_cf = self.make_workspace(
            card_id="TCF1",
            card_text=make_card_text(
                card_id="TCF1",
                exec_line="已完成（工具：CLI｜模型：locallab-70b｜家族：【LocalLab】｜日期：2026-12-27）",
                override_reviewer="@LocalLabReviewer",
            ),
        )
        p_cf_block = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_cf), "--card", "TCF1",
                "--config", str(v2_cfg),
                "--state-path", str(self.state_dir / "cf_state.json"),
                "--dry-run",
            ],
        )
        self.assertNotEqual(p_cf_block.returncode, 0, msg="Same custom family must be mutually excluded")
        self.assertIn("家族互斥拦阻", p_cf_block.stderr)

        # Workspace handoff_config.json custom family recognized; UNKNOWN spoofing in handoff_config blocked
        ws_hc = self.make_workspace(
            card_id="TCF2",
            card_text=make_card_text(
                card_id="TCF2",
                exec_line="已完成（工具：CLI｜模型：acmemodel-9b｜家族：【AcmeLab】｜日期：2026-12-27）",
            ),
        )
        (ws_hc / "handoff_config.json").write_text(
            json.dumps({"custom_families": {"AcmeLab": ["acmelab", "acmemodel"]}}, ensure_ascii=False),
            encoding="utf-8",
        )
        p_hc_ok = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_hc), "--card", "TCF2",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "cf_state.json"),
                "--dry-run",
            ],
        )
        self.assertEqual(p_hc_ok.returncode, 0, msg=p_hc_ok.stderr)
        self.assertEqual(json.loads(p_hc_ok.stdout)["effective_exec_families"], ["AcmeLab"])

        (ws_hc / "handoff_config.json").write_text(
            json.dumps({"custom_families": {"UNKNOWN": ["spoof"]}}, ensure_ascii=False),
            encoding="utf-8",
        )
        p_hc_spoof = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_hc), "--card", "TCF2",
                "--config", str(self.config_path),
                "--state-path", str(self.state_dir / "cf_state.json"),
                "--dry-run",
            ],
        )
        self.assertNotEqual(p_hc_spoof.returncode, 0, msg="UNKNOWN custom family in handoff_config must be rejected")

    def test_v060_fallback_source_next_reviewer_and_exclude_reviewer(self) -> None:
        ws = self.make_workspace(
            card_id="TFS1",
            card_text=make_card_text(
                card_id="TFS1",
                product_type="纯文本论文汇报（须跨模型家族独立复核）",
            ),
        )
        state_path = self.state_dir / "fs_state.json"

        # 1. Primary vs --fallback-source (next / index / provider name / primary / invalid)
        p_prim = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TFS1",
                "--config", str(self.config_path), "--state-path", str(state_path),
                "--mode", "mcp-lock", "--dry-run",
            ],
        )
        self.assertEqual(p_prim.returncode, 0, msg=p_prim.stderr)
        d_prim = json.loads(p_prim.stdout)
        self.assertEqual(d_prim["source"], "primary-gateway")
        self.assertFalse(d_prim["fallback_source_used"])

        p_fb_next = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TFS1",
                "--config", str(self.config_path), "--state-path", str(state_path),
                "--mode", "mcp-lock", "--fallback-source", "--dry-run",
            ],
        )
        self.assertEqual(p_fb_next.returncode, 0, msg=p_fb_next.stderr)
        d_fb_next = json.loads(p_fb_next.stdout)
        self.assertEqual(d_fb_next["source"], "direct-api")
        self.assertEqual(d_fb_next["reviewer"]["active_source"], "direct-api")
        self.assertTrue(d_fb_next["fallback_source_used"])
        self.assertEqual(d_fb_next["mcp_payload_preview"]["args"]["model"], "direct/deepseek-flash")
        self.assertNotEqual(d_fb_next["fingerprint"], d_prim["fingerprint"])

        p_fb_idx = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TFS1",
                "--config", str(self.config_path), "--state-path", str(state_path),
                "--mode", "mcp-lock", "--fallback-source", "1", "--dry-run",
            ],
        )
        self.assertEqual(p_fb_idx.returncode, 0, msg=p_fb_idx.stderr)
        d_fb_idx = json.loads(p_fb_idx.stdout)
        self.assertEqual(d_fb_idx["source"], "backup-gateway")
        self.assertEqual(d_fb_idx["fallback_index"], 1)

        p_fb_bad = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TFS1",
                "--config", str(self.config_path), "--state-path", str(state_path),
                "--mode", "mcp-lock", "--fallback-source", "nonexistent-provider", "--dry-run",
            ],
        )
        self.assertNotEqual(p_fb_bad.returncode, 0)

        # Cross-family enforcement on fallback model (if fallback model matches exec family -> block!)
        bad_fb_cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
        bad_fb_cfg["assistants"]["reviewer-prose"]["fallbacks"][0]["model"] = "google/gemini-4-neon"
        bad_fb_path = self.tmp / "bad-fallback-family.json"
        bad_fb_path.write_text(json.dumps(bad_fb_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        p_fb_cross = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TFS1",
                "--config", str(bad_fb_path), "--state-path", str(state_path),
                "--mode", "mcp-lock", "--fallback-source", "direct-api", "--dry-run",
            ],
        )
        self.assertNotEqual(p_fb_cross.returncode, 0, msg="Fallback model matching exec family must be blocked")

        # 2. --next-reviewer & --exclude-reviewer strictly skip same-family & excluded; block when exhausted
        p_next = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TFS1",
                "--config", str(self.config_path), "--state-path", str(state_path),
                "--next-reviewer", "--dry-run",
            ],
        )
        self.assertEqual(p_next.returncode, 0, msg=p_next.stderr)
        self.assertEqual(json.loads(p_next.stdout)["reviewer"]["id"], "reviewer-code")

        p_excl = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TFS1",
                "--config", str(self.config_path), "--state-path", str(state_path),
                "--exclude-reviewer", "reviewer-prose,reviewer-code", "--dry-run",
            ],
        )
        self.assertEqual(p_excl.returncode, 0, msg=p_excl.stderr)
        self.assertEqual(json.loads(p_excl.stdout)["reviewer"]["id"], "reviewer-alt")

        p_none = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TFS1",
                "--config", str(self.config_path), "--state-path", str(state_path),
                "--exclude-reviewer", "reviewer-prose,reviewer-code,reviewer-alt", "--dry-run",
            ],
        )
        self.assertNotEqual(p_none.returncode, 0, msg="Exhausted reviewer pool must hard-block")

    def test_v060_reverify_prev_report_and_multiline_reviewer_compat(self) -> None:
        multiline_card = textwrap.dedent(
            """\
            # 任务卡 TRV1：多行复核与复验新窗测试

            > 产物类型：分析建模（须跨模型家族独立复核）

            ## 进度回写

            - 状态：🟡待复核
            - 执行方：已完成（工具：Antigravity｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-27）
            - 复核方（一审）：NEEDS_FIX（模型：SWE-2.1｜家族：【Cognition】｜报告：文档/TRV1_r1.md）
            - 复核方（二审）：待复验
            - 主控：已派返修

            ## 📋 独立复核提示词

            ```text
            请作为【TRV1】独立复核方核验产物并输出 PASS 或 NEEDS_FIX。
            ```
            """
        )
        ws = self.make_workspace(card_id="TRV1", card_text=multiline_card)
        state_path = self.state_dir / "reverify_state.json"

        # --reverify without --prev-report blocked; --prev-report without --reverify blocked; missing file blocked
        self.assertNotEqual(self.run_script(
            TRIGGER_SCRIPT,
            ["--workspace", str(ws), "--card", "TRV1", "--reverify", "--config", str(self.config_path), "--dry-run"],
        ).returncode, 0)
        self.assertNotEqual(self.run_script(
            TRIGGER_SCRIPT,
            ["--workspace", str(ws), "--card", "TRV1", "--prev-report", "文档/missing.md", "--config", str(self.config_path), "--dry-run"],
        ).returncode, 0)
        self.assertNotEqual(self.run_script(
            TRIGGER_SCRIPT,
            ["--workspace", str(ws), "--card", "TRV1", "--reverify", "--prev-report", "文档/missing.md", "--config", str(self.config_path), "--dry-run"],
        ).returncode, 0)

        # Round 1 dry-run (multi-line reviewer rows parsed cleanly)
        p_r1 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRV1",
                "--config", str(self.config_path), "--state-path", str(state_path),
                "--mode", "mcp-lock", "--dry-run",
            ],
        )
        self.assertEqual(p_r1.returncode, 0, msg=p_r1.stderr)
        d_r1 = json.loads(p_r1.stdout)
        self.assertGreaterEqual(len(d_r1.get("existing_reviewer_rows", [])), 2)

        # --reverify --prev-report produces distinct fp, injects cold-read & report path, and changes fp when report changes
        prev_rep = ws / "文档" / "TRV1_r1.md"
        prev_rep.write_text("# R1\n\n## 会出错\n\n1. 旧缺陷A\n\nNEEDS_FIX\n", encoding="utf-8", newline="\n")
        p_rv1 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRV1",
                "--reverify", "--prev-report", "文档/TRV1_r1.md",
                "--config", str(self.config_path), "--state-path", str(state_path),
                "--mode", "mcp-lock", "--dry-run",
            ],
        )
        self.assertEqual(p_rv1.returncode, 0, msg=p_rv1.stderr)
        d_rv1 = json.loads(p_rv1.stdout)
        self.assertTrue(d_rv1["reverify"])
        self.assertNotEqual(d_rv1["fingerprint"], d_r1["fingerprint"])
        rv_prompt = d_rv1["mcp_payload_preview"]["args"]["prompt"]
        self.assertIn("TRV1_r1.md", rv_prompt)
        self.assertIn("会出错", rv_prompt)

        prev_rep.write_text("# R1\n\n## 会出错\n\n1. 更新后的旧缺陷B\n\nNEEDS_FIX\n", encoding="utf-8", newline="\n")
        p_rv2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRV1",
                "--reverify", "--prev-report", "文档/TRV1_r1.md",
                "--config", str(self.config_path), "--state-path", str(state_path),
                "--mode", "mcp-lock", "--dry-run",
            ],
        )
        self.assertEqual(p_rv2.returncode, 0, msg=p_rv2.stderr)
        d_rv2 = json.loads(p_rv2.stdout)
        self.assertNotEqual(d_rv2["fingerprint"], d_rv1["fingerprint"])

    def test_v060_trigger_mapped_drive_mode_b_ref_and_unbracketed_family_boundary(self) -> None:
        mod = self.load_module(TRIGGER_SCRIPT, "trigger_review_v060_mod")

        # 1. Unparenthesized family boundary parsing (no false UNKNOWN, multi-family still caught)
        self.assertEqual(mod.detect_families("已完成（工具 CLI / 模型 Gemini / 家族 Google / 开工 2026-12-27）"), {"Google"})
        self.assertEqual(mod.detect_families("已完成（工具：CLI / 家族：Google / 成员快照 runs/s.json）"), {"Google"})
        self.assertEqual(mod.detect_families("已完成（工具：CLI｜家族：Google｜日期：2026-12-27）"), {"Google"})
        self.assertEqual(mod.detect_families("已完成（工具：CLI / 家族：Google/Anthropic / 开工 2026-12-27）"), {"Google", "Anthropic"})
        self.assertIn("UNKNOWN", mod.detect_families("已完成（工具：CLI｜家族：MysteryVendor999｜日期：2026-12-27）"))

        # 2. Simulated Windows mapped drive X:\proj -> \\nas\share\proj
        orig_resolve = Path.resolve

        def fake_resolve(self_p: Path, strict: bool = False) -> Path:
            s = str(self_p)
            if s.upper().startswith("X:\\PROJ"):
                return Path(r"\\nas\share\proj" + s[7:])
            return orig_resolve(self_p, strict=strict)

        with mock.patch.object(Path, "resolve", fake_resolve):
            dp_def = mod.display_path(r"X:\proj\sub", expand_unc=False)
            dp_exp = mod.display_path(r"X:\proj\sub", expand_unc=True)
            self.assertTrue(str(dp_def).upper().startswith("X:\\PROJ"))
            self.assertTrue(str(dp_exp).startswith(r"\\nas\share\proj"))
            self.assertEqual(mod.canonical_path(r"X:\proj\sub"), mod.canonical_path(r"\\nas\share\proj\sub"))
            m_key, m_amb = mod._match_live_review_session(
                {"client_ref": "review-x-1", "agent": "pi", "workspace": r"X:\proj"},
                [{"sessionKey": "pi:nas-rev-1", "agent": "pi", "workdir": r"\\nas\share\proj", "clientRef": "review-x-1"}],
            )
            self.assertEqual((m_key, m_amb), ("pi:nas-rev-1", []))

        # 3. Real directory junction/symlink test for trigger_review.py display vs canonical fp + --expand-unc
        real_ws = self.make_workspace(card_id="TJRV")
        alias_ws = self.tmp / "alias_ws_trigger"
        if self.make_dir_alias(alias_ws, real_ws):
            d_alias = json.loads(self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(alias_ws), "--card", "TJRV",
                    "--config", str(self.config_path), "--state-path", str(self.state_dir / "junc_rv.json"),
                    "--mode", "mcp-lock", "--dry-run",
                ],
            ).stdout)
            d_real = json.loads(self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(real_ws), "--card", "TJRV",
                    "--config", str(self.config_path), "--state-path", str(self.state_dir / "junc_rv.json"),
                    "--mode", "mcp-lock", "--dry-run",
                ],
            ).stdout)
            self.assertEqual(d_alias["mcp_payload_preview"]["args"]["workdir"], str(alias_ws))
            self.assertIn(str(alias_ws), d_alias["mcp_payload_preview"]["args"]["prompt"])
            self.assertEqual(d_alias["fingerprint"], d_real["fingerprint"])

            d_exp = json.loads(self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(alias_ws), "--card", "TJRV",
                    "--config", str(self.config_path), "--state-path", str(self.state_dir / "junc_rv.json"),
                    "--mode", "mcp-lock", "--expand-unc", "--dry-run",
                ],
            ).stdout)
            self.assertEqual(d_exp["mcp_payload_preview"]["args"]["workdir"], str(real_ws.resolve()))

        # 4. Mode B [review_ref:<client_ref>] (even when truncated), pending_record fields, and crash --reconcile
        long_prompt_card = make_card_text(card_id="TMB1").replace(
            "请作为【TMB1】独立复核方核验产物并输出 PASS 或 NEEDS_FIX。",
            "请核验：" + ("很长的复核要求明细。" * 600),
        )
        ws_mb = self.make_workspace(card_id="TMB1", card_text=long_prompt_card)
        mb_state = self.state_dir / "mode_b_state.json"
        mb_locks = self.state_dir / "mode_b_locks"
        self.set_behavior({"prompt_session_key": "pi:mode-b-live-1"})

        p_mb = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_mb), "--card", "TMB1",
                "--config", str(self.config_path),
                "--state-path", str(mb_state), "--lock-dir", str(mb_locks),
                "--mirasim-cmd", str(self.mock_cli),
                "--mode", "prompt",
            ],
        )
        self.assertEqual(p_mb.returncode, 0, msg=p_mb.stderr)
        mb_out = json.loads(p_mb.stdout)
        mb_ref = mb_out["client_ref"]
        prompt_calls = [c for c in self.read_mock_calls() if "prompt" in c["args"]]
        sent_text = prompt_calls[-1]["args"][prompt_calls[-1]["args"].index("--text") + 1]
        self.assertTrue(sent_text.startswith(f"[review_ref:{mb_ref}]\n"), msg=f"Mode B missing review_ref header: {sent_text[:80]!r}")

        # Verify ledger stores agent/model/effort/source and simulated crash reconciles cleanly via [review_ref:...]
        mb_ledger = json.loads(mb_state.read_text(encoding="utf-8"))
        mb_fp = mb_out["fingerprint"]
        mb_rec = mb_ledger["triggered"][mb_fp]
        self.assertEqual(mb_rec["agent"], "pi")
        self.assertEqual(mb_rec["model"], "pi-native:devin/swe-2.1")
        self.assertEqual(mb_rec["effort"], "max")
        self.assertEqual(mb_rec["source"], "primary-gateway")

        # Turn record into crashed pending (dead PID) and reconcile via Mode B preview tag
        mb_rec["status"] = "pending"
        mb_rec["sessionKey"] = None
        mb_rec["pid"] = 999999
        mb_rec["started_at"] = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
        mb_state.write_text(json.dumps(mb_ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        self.set_behavior({
            "sessions": [{
                "sessionKey": "pi:mode-b-recovered",
                "agent": "pi",
                "workdir": str(ws_mb),
                "preview": f"[review_ref:{mb_ref}]\n任务卡路径：...",
            }]
        })
        p_rec = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--reconcile", "--fp", mb_fp,
                "--state-path", str(mb_state), "--lock-dir", str(mb_locks),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_rec.returncode, 0, msg=p_rec.stderr)
        rec_out = json.loads(p_rec.stdout)
        self.assertEqual(rec_out["pending_results"][0]["outcome"], "reconciled_success")
        self.assertEqual(rec_out["pending_results"][0]["sessionKey"], "pi:mode-b-recovered")

    def test_r2_p1_source_model_separation_nfkc_and_next_reviewer_cross_family(self) -> None:
        ws_google = self.make_workspace(card_id="TR2A1")
        ws_anth = self.make_workspace(
            card_id="TR2A2",
            card_text=make_card_text(
                card_id="TR2A2",
                exec_line="已完成（工具：CLI｜模型：Claude Opus 5.5｜家族：【Anthropic】｜日期：2026-12-27）",
            ),
        )
        base_cfg_a = json.loads(self.config_path.read_text(encoding="utf-8"))
        st_a = self.state_dir / "st_r2_a.json"

        # 1. All poisoned/ambiguous/unidentifiable/NFKC-UNKNOWN/multi-family fallbacks rejected fail-closed
        #    Test each poisoned fallback in an isolated config so load-time UNKNOWN rejection never masks
        #    selection-time source/model separation checks.
        bad_fallbacks = [
            {"source": "bad-multi", "agent": "pi", "model": "deepseek-gateway/gemini-4", "effort": "high"},
            {"source": "bad-unk", "agent": "pi", "model": "UNKNOWN", "effort": "high"},
            {"source": "bad-fw-unk", "agent": "pi", "model": "\uff35\uff2e\uff2b\uff2e\uff2f\uff37\uff2e", "effort": "high"},
            {"source": "bad-empty", "agent": "pi", "model": "", "effort": "high"},
            {"source": "bad-mystery-no-fam", "agent": "pi", "model": "internal-router-7", "effort": "high"},
            {"source": "bad-mystery-google", "agent": "pi", "model": "internal-router-7", "family": "Google", "effort": "high"},
            {"source": "bad-mystery-ds", "agent": "pi", "model": "internal-router-7", "family": "DeepSeek", "effort": "high"},
            {"source": "bad-wrong-model", "agent": "pi", "model": "deepseek-flash", "effort": "high"},
            {"source": "bad-gw-only", "agent": "pi", "model": "cognition-gateway/internal-7", "effort": "high"},
        ]
        for fb_entry in bad_fallbacks:
            bad_src = fb_entry["source"]
            cfg_bad = json.loads(json.dumps(base_cfg_a))
            cfg_bad["assistants"]["reviewer-code"]["fallbacks"] = [fb_entry]
            cfg_bad_path = self.tmp / f"cfg_r2_a_{bad_src}.json"
            cfg_bad_path.write_text(json.dumps(cfg_bad, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
            p_bad = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws_google), "--card", "TR2A1",
                    "--config", str(cfg_bad_path), "--state-path", str(st_a),
                    "--mode", "mcp-lock", "--fallback-source", bad_src, "--dry-run",
                ],
            )
            self.assertNotEqual(p_bad.returncode, 0, msg=f"Fallback {bad_src} must be rejected; stdout={p_bad.stdout}")

        # Multi-family `deepseek-gateway/gemini-4` rejected even on DeepSeek reviewer with Anthropic exec
        cfg_ds_multi = json.loads(json.dumps(base_cfg_a))
        cfg_ds_multi["assistants"]["reviewer-prose"]["fallbacks"].append(
            {"source": "bad-ds-multi", "agent": "pi", "model": "deepseek-gateway/gemini-4", "effort": "high"}
        )
        cfg_ds_multi_path = self.tmp / "cfg_r2_a_ds_multi.json"
        cfg_ds_multi_path.write_text(json.dumps(cfg_ds_multi, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        p_ds_multi = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_anth), "--card", "TR2A2",
                "--reviewer", "reviewer-prose",
                "--config", str(cfg_ds_multi_path), "--state-path", str(st_a),
                "--mode", "mcp-lock", "--fallback-source", "bad-ds-multi", "--dry-run",
            ],
        )
        self.assertNotEqual(p_ds_multi.returncode, 0, msg="Multi-family model string must fail closed")

        # Valid explicit matching family, valid recognizable fallback, and exact vendor/model pass on clean config
        cfg_good = json.loads(json.dumps(base_cfg_a))
        cfg_good["assistants"]["reviewer-code"]["fallbacks"] = [
            {"source": "good-explicit", "agent": "pi", "model": "internal-router-7", "family": "Cognition", "effort": "high"},
            {"source": "good-lab3", "agent": "pi", "model": "backup/swe-2.1", "effort": "high", "route": "own", "assistant": "asst-fb", "use_assistant": True},
        ]
        cfg_good["assistants"]["reviewer-prose"]["fallbacks"].append(
            {"source": "good-exact-vendor", "agent": "pi", "model": "deepseek/v3", "effort": "high"}
        )
        cfg_good_path = self.tmp / "cfg_r2_a_good.json"
        cfg_good_path.write_text(json.dumps(cfg_good, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        for rev_flag, good_src in (([], "good-explicit"), ([], "good-lab3"), (["--reviewer", "reviewer-prose"], "good-exact-vendor")):
            p_ok = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws_google), "--card", "TR2A1", *rev_flag,
                    "--config", str(cfg_good_path), "--state-path", str(st_a),
                    "--mode", "mcp-lock", "--fallback-source", good_src, "--dry-run",
                ],
            )
            self.assertEqual(p_ok.returncode, 0, msg=f"Valid fallback {good_src} failed: {p_ok.stderr}")

        # 2. --next-reviewer skips BOTH primary R0 AND any reviewer sharing R0's family
        cfg_next = {
            "version": 2,
            "default_port": 4970,
            "default_room": "general",
            "default_order": {
                "code_and_analysis": ["r1", "r2", "r3"],
                "prose_and_report": ["r1", "r2", "r3"],
            },
            "assistants": {
                "r1": {
                    "id": "r1", "uid": "ai-r1", "name": "R1", "family": "Cognition",
                    "prompt_fallback": {"agent": "pi", "model": "devin/swe-2.1", "effort": "high"},
                    "fallbacks": [],
                },
                "r2": {
                    "id": "r2", "uid": "ai-r2", "name": "R2", "family": "Cognition",
                    "prompt_fallback": {"agent": "pi", "model": "backup/swe-2.1", "effort": "high"},
                    "fallbacks": [],
                },
                "r3": {
                    "id": "r3", "uid": "ai-r3", "name": "R3", "family": "OpenAI",
                    "prompt_fallback": {"agent": "codex", "model": "gpt-6.2-sol", "effort": "xhigh"},
                    "fallbacks": [],
                },
            },
        }
        cfg_next_path = self.tmp / "cfg_r2_next.json"
        cfg_next_path.write_text(json.dumps(cfg_next, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        p_n = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_google), "--card", "TR2A1",
                "--config", str(cfg_next_path), "--state-path", str(self.state_dir / "st_r2_next.json"),
                "--next-reviewer", "--dry-run",
            ],
        )
        self.assertEqual(p_n.returncode, 0, msg=p_n.stderr)
        d_n = json.loads(p_n.stdout)
        self.assertEqual(d_n["reviewer"]["id"], "r3")
        self.assertEqual(d_n["reviewer"]["family"], "OpenAI")
        self.assertIn("skipped_same_family_as_primary=r2", d_n["selection_reason"])

        # --next-reviewer + poisoned fallback on selected r3 still blocked fail-closed
        for bsrc, bad_model in (("bad-unk", "UNKNOWN"), ("bad-multi", "deepseek-gateway/gemini-4")):
            cfg_nb = json.loads(json.dumps(cfg_next))
            cfg_nb["assistants"]["r3"]["fallbacks"] = [{"source": bsrc, "agent": "codex", "model": bad_model}]
            cfg_nb_path = self.tmp / f"cfg_r2_next_{bsrc}.json"
            cfg_nb_path.write_text(json.dumps(cfg_nb, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
            p_nb = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws_google), "--card", "TR2A1",
                    "--config", str(cfg_nb_path), "--state-path", str(self.state_dir / "st_r2_next.json"),
                    "--next-reviewer", "--fallback-source", bsrc, "--mode", "mcp-lock", "--dry-run",
                ],
            )
            self.assertNotEqual(p_nb.returncode, 0, msg=f"--next-reviewer + {bsrc} must block")

        # Exhausted when only same-family reviewers remain
        cfg_same_only = dict(cfg_next)
        cfg_same_only["assistants"] = {"r1": cfg_next["assistants"]["r1"], "r2": cfg_next["assistants"]["r2"]}
        cfg_same_only["default_order"] = {"code_and_analysis": ["r1", "r2"], "prose_and_report": ["r1", "r2"]}
        cfg_same_path = self.tmp / "cfg_r2_same_only.json"
        cfg_same_path.write_text(json.dumps(cfg_same_only, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        p_exh = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_google), "--card", "TR2A1",
                "--config", str(cfg_same_path), "--state-path", str(self.state_dir / "st_r2_next.json"),
                "--next-reviewer", "--dry-run",
            ],
        )
        self.assertNotEqual(p_exh.returncode, 0)

    def test_r2_p1_delivery_routing_fallback_reverify_and_v1_paren_compat(self) -> None:
        ws = self.make_workspace(card_id="TR2B1")
        ws_anth = self.make_workspace(
            card_id="TR2B2",
            card_text=make_card_text(
                card_id="TR2B2",
                exec_line="已完成（工具：CLI｜模型：Claude Opus 5.5｜家族：【Anthropic】｜日期：2026-12-27）",
            ),
        )
        prev_rep = ws / "文档" / "TR2B1_prev.md"
        prev_rep.write_text("# Prev\n\n## 会出错\n1. bug\n\nNEEDS_FIX\n", encoding="utf-8", newline="\n")

        cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
        cfg["assistants"]["reviewer-code"]["fallbacks"] = [
            {
                "source": "good-lab3",
                "agent": "pi",
                "model": "backup/swe-2.1",
                "effort": "high",
                "route": "own",
                "assistant": "asst-fb",
                "use_assistant": True,
            }
        ]
        cfg_path = self.tmp / "cfg_r2_b.json"
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")

        # 1. Explicit --mode chat rejected with CHAT_MODE_UNSUPPORTED for --fallback-source and --reverify
        for extra in (
            ["--fallback-source", "good-lab3"],
            ["--reverify", "--prev-report", "文档/TR2B1_prev.md"],
        ):
            p_chat = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TR2B1",
                    "--config", str(cfg_path), "--state-path", str(self.state_dir / "st_r2_b.json"),
                    "--mode", "chat", *extra, "--dry-run",
                ],
            )
            self.assertNotEqual(p_chat.returncode, 0)
            self.assertIn("CHAT_MODE_UNSUPPORTED", p_chat.stderr)

        # 2. --mode auto with --fallback-source only -> routes to prompt (0 chat calls) with exact fallback args
        if self.log_file.exists():
            self.log_file.unlink()
        p_auto_fb = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR2B1",
                "--config", str(cfg_path),
                "--state-path", str(self.state_dir / "st_r2_b_fb.json"),
                "--lock-dir", str(self.state_dir / "locks_r2_b_fb"),
                "--mirasim-cmd", str(self.mock_cli),
                "--mode", "auto", "--fallback-source", "good-lab3",
            ],
        )
        self.assertEqual(p_auto_fb.returncode, 0, msg=p_auto_fb.stderr)
        d_fb = json.loads(p_auto_fb.stdout)
        self.assertEqual(d_fb["delivery_mode"], "prompt")
        self.assertTrue(d_fb["auto_routed_to_prompt"])
        fb_calls = self.read_mock_calls()
        self.assertEqual(len(fb_calls), 1)
        fb_args = fb_calls[0]["args"]
        self.assertIn("prompt", fb_args)
        self.assertNotIn("chat", fb_args)
        self.assertEqual(fb_args[fb_args.index("--model") + 1], "backup/swe-2.1")
        self.assertEqual(fb_args[fb_args.index("--agent") + 1], "pi")
        self.assertEqual(fb_args[fb_args.index("--effort") + 1], "high")
        self.assertEqual(fb_args[fb_args.index("--route") + 1], "own")
        self.assertEqual(fb_args[fb_args.index("--assistant") + 1], "asst-fb")

        # 3. --mode auto with --reverify only -> routes to prompt (0 chat calls)
        self.log_file.unlink()
        p_auto_rev = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR2B1",
                "--config", str(cfg_path),
                "--state-path", str(self.state_dir / "st_r2_b_rev.json"),
                "--lock-dir", str(self.state_dir / "locks_r2_b_rev"),
                "--mirasim-cmd", str(self.mock_cli),
                "--mode", "auto", "--reverify", "--prev-report", "文档/TR2B1_prev.md",
            ],
        )
        self.assertEqual(p_auto_rev.returncode, 0, msg=p_auto_rev.stderr)
        d_rev = json.loads(p_auto_rev.stdout)
        self.assertEqual(d_rev["delivery_mode"], "prompt")
        self.assertTrue(d_rev["auto_routed_to_prompt"])
        rev_calls = self.read_mock_calls()
        self.assertEqual(len(rev_calls), 1)
        self.assertIn("prompt", rev_calls[0]["args"])
        self.assertNotIn("chat", rev_calls[0]["args"])

        # 4. --mode mcp-lock with --fallback-source + --reverify keeps sessionKey=null and fallback args
        p_mcp = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR2B1",
                "--config", str(cfg_path),
                "--state-path", str(self.state_dir / "st_r2_b_mcp.json"),
                "--lock-dir", str(self.state_dir / "locks_r2_b_mcp"),
                "--mode", "mcp-lock", "--fallback-source", "good-lab3",
                "--reverify", "--prev-report", "文档/TR2B1_prev.md",
            ],
        )
        self.assertEqual(p_mcp.returncode, 0, msg=p_mcp.stderr)
        mcp_args = json.loads(p_mcp.stdout)["mcp_payload"]["args"]
        self.assertIsNone(mcp_args["sessionKey"])
        self.assertEqual(mcp_args["model"], "backup/swe-2.1")
        self.assertEqual(mcp_args["route"], "own")
        self.assertEqual(mcp_args["assistant"], "asst-fb")

        # 5. Normal --mode auto (no fallback, no reverify) still uses chat
        self.log_file.unlink()
        p_norm = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR2B1",
                "--config", str(cfg_path),
                "--state-path", str(self.state_dir / "st_r2_b_norm.json"),
                "--lock-dir", str(self.state_dir / "locks_r2_b_norm"),
                "--mirasim-cmd", str(self.mock_cli),
                "--mode", "auto",
            ],
        )
        self.assertEqual(p_norm.returncode, 0, msg=p_norm.stderr)
        self.assertEqual(json.loads(p_norm.stdout)["delivery_mode"], "chat")
        self.assertTrue(all("chat" in c["args"] for c in self.read_mock_calls()))

        # 6. v1 parenthetical family compat: valid normalize cleanly; mismatched/UNKNOWN rejected
        for label, expected_fam, model_id in (
            ("OpenAI (GPT)", "OpenAI", "gpt-6.2-sol"),
            ("智谱 (GLM)", "GLM", "glm-5.3"),
            ("智谱（GLM）", "GLM", "glm-5.3"),
            ("Anthropic (Claude)", "Anthropic", "claude-opus-5-5"),
            ("Google (Gemini)", "Google", "gemini-4-neon"),
        ):
            v1p = self.tmp / f"v1_paren_{expected_fam}.json"
            v1p.write_text(json.dumps({
                "default_port": 4970,
                "assistants": {
                    "rev": {
                        "id": "rev", "uid": "ai-rev", "name": "Rev", "family": label,
                        "prompt_fallback": {"agent": "pi", "model": model_id, "effort": "high"},
                    }
                },
            }, ensure_ascii=False), encoding="utf-8", newline="\n")
            use_ws = ws_anth if expected_fam == "Google" else ws
            use_cid = "TR2B2" if expected_fam == "Google" else "TR2B1"
            p_v1 = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(use_ws), "--card", use_cid,
                    "--config", str(v1p), "--state-path", str(self.state_dir / "st_v1_p.json"),
                    "--dry-run",
                ],
            )
            self.assertEqual(p_v1.returncode, 0, msg=f"v1 paren {label!r} failed: {p_v1.stderr}")
            self.assertEqual(json.loads(p_v1.stdout)["reviewer"]["family"], expected_fam)

        for bad_paren in ("OpenAI (Google)", "OpenAI (UNKNOWN)", "UNKNOWN (OpenAI)", "OpenAI (FooBar)", "OpenAI (GPT+Claude)"):
            v1b = self.tmp / "v1_paren_bad.json"
            v1b.write_text(json.dumps({
                "default_port": 4970,
                "assistants": {
                    "rev": {
                        "id": "rev", "uid": "ai-rev", "name": "Rev", "family": bad_paren,
                        "prompt_fallback": {"agent": "pi", "model": "gpt-6.2-sol", "effort": "high"},
                    }
                },
            }, ensure_ascii=False), encoding="utf-8", newline="\n")
            p_v1b = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TR2B1",
                    "--config", str(v1b), "--state-path", str(self.state_dir / "st_v1_p.json"),
                    "--dry-run",
                ],
            )
            self.assertNotEqual(p_v1b.returncode, 0, msg=f"Invalid v1 paren {bad_paren!r} must be rejected")

    def test_r3_p1_runtime_custom_families_alias_conflict_fail_closed(self) -> None:
        ws = self.tmp / "ws_r3_cf_conflict"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        (ws / "文档" / "任务卡" / "TR3CF_work.md").write_text(
            make_card_text(
                card_id="TR3CF",
                status="🟡待复核",
                exec_line="已完成（模型：local-llm｜家族 local-llm / 开工 2026-12-27）",
                override_reviewer="@OtherRev",
            ),
            encoding="utf-8",
            newline="\n",
        )
        state_path = self.state_dir / "st_r3_cf.json"

        # Case 1 & 2: workspace claims local-llm for Other, assistant config claims LocalLab (and reverse + case variant)
        conflict_pairs = [
            ({"Other": ["local-llm"]}, {"LocalLab": ["local-llm"]}),
            ({"LocalLab": ["local-llm"]}, {"Other": ["LOCAL-LLM"]}),
            ({"Other": ["LocalLab"]}, {"LocalLab": ["local-llm"]}),
        ]
        for idx, (ws_cf, cfg_cf) in enumerate(conflict_pairs):
            hc_path = ws / "handoff_config.json"
            hc_text = json.dumps({"custom_families": ws_cf}, ensure_ascii=False, indent=2) + "\n"
            hc_path.write_text(hc_text, encoding="utf-8", newline="\n")
            cfg_p = self.tmp / f"cfg_r3_cf_{idx}.json"
            cfg_text = json.dumps({
                "version": 2,
                "default_port": 4970,
                "custom_families": cfg_cf,
                "assistants": {
                    "other-rev": {
                        "id": "other-rev",
                        "uid": "ai-other-rev",
                        "name": "OtherRev",
                        "family": "Other",
                        "aliases": ["OtherRev", "other-rev"],
                        "prompt_fallback": {"agent": "pi", "model": "other-model-1", "effort": "high"},
                    },
                },
                "default_order": {"code_and_analysis": ["other-rev"], "prose_and_report": ["other-rev"]},
            }, ensure_ascii=False, indent=2) + "\n"
            cfg_p.write_text(cfg_text, encoding="utf-8", newline="\n")

            for extra in (["--dry-run"], ["--mode", "mcp-lock"]):
                p = self.run_script(
                    TRIGGER_SCRIPT,
                    [
                        "--workspace", str(ws), "--card", "TR3CF",
                        "--config", str(cfg_p), "--state-path", str(state_path),
                        "--mirasim-cmd", str(self.mock_cli),
                        "--skip-check", *extra,
                    ],
                )
                self.assertNotEqual(p.returncode, 0, msg=f"Conflict pair #{idx} {extra} must fail-closed: {p.stdout}")
                self.assertIn("CUSTOM_FAMILY_ALIAS_CONFLICT", p.stderr + p.stdout)
                self.assertFalse(state_path.exists(), msg="No lock file may be created on alias conflict")
                self.assertEqual(self.read_mock_calls(), [])
                self.assertEqual(hc_path.read_text(encoding="utf-8"), hc_text)
                self.assertEqual(cfg_p.read_text(encoding="utf-8"), cfg_text)

        # Positive control: aligned LocalLab (no conflict) allows Other reviewer; aligned Other triggers same-family block
        (ws / "handoff_config.json").write_text(
            json.dumps({"custom_families": {"LocalLab": ["local-llm"]}}, ensure_ascii=False),
            encoding="utf-8",
            newline="\n",
        )
        cfg_clean = self.tmp / "cfg_r3_cf_clean.json"
        cfg_clean.write_text(json.dumps({
            "version": 2,
            "default_port": 4970,
            "custom_families": {"LocalLab": ["local-llm"], "Other": ["other-model"]},
            "assistants": {
                "other-rev": {
                    "id": "other-rev",
                    "uid": "ai-other-rev",
                    "name": "OtherRev",
                    "family": "Other",
                    "aliases": ["OtherRev"],
                    "prompt_fallback": {"agent": "pi", "model": "other-model-1", "effort": "high"},
                },
            },
        }, ensure_ascii=False), encoding="utf-8", newline="\n")
        p_ok = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR3CF",
                "--config", str(cfg_clean), "--state-path", str(state_path),
                "--skip-check", "--dry-run",
            ],
        )
        self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr + p_ok.stdout)
        self.assertEqual(json.loads(p_ok.stdout)["reviewer"]["family"], "Other")

        # Aligned Other on both sides -> same-family blocked
        (ws / "handoff_config.json").write_text(
            json.dumps({"custom_families": {"Other": ["local-llm"]}}, ensure_ascii=False),
            encoding="utf-8",
            newline="\n",
        )
        cfg_same = self.tmp / "cfg_r3_cf_same.json"
        cfg_same.write_text(json.dumps({
            "version": 2,
            "default_port": 4970,
            "custom_families": {"Other": ["local-llm", "other-model"]},
            "assistants": {
                "other-rev": {
                    "id": "other-rev",
                    "uid": "ai-other-rev",
                    "name": "OtherRev",
                    "family": "Other",
                    "aliases": ["OtherRev"],
                    "prompt_fallback": {"agent": "pi", "model": "other-model-1", "effort": "high"},
                },
            },
        }, ensure_ascii=False), encoding="utf-8", newline="\n")
        p_same = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR3CF",
                "--config", str(cfg_same), "--state-path", str(state_path),
                "--skip-check", "--mode", "mcp-lock",
            ],
        )
        self.assertNotEqual(p_same.returncode, 0)
        self.assertFalse(state_path.exists())

    def test_r3_p1_full_chain_cf_whitespace_unknown_and_norm_reviewer_hard_block(self) -> None:
        ws = self.tmp / "ws_r3_cf_chain"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        (ws / "文档" / "任务卡" / "TR3C_work.md").write_text(
            make_card_text(card_id="TR3C", status="🟡待复核"),
            encoding="utf-8",
            newline="\n",
        )
        state_path = self.state_dir / "st_r3_chain.json"

        def _base_cfg() -> dict:
            return {
                "version": 2,
                "default_port": 4970,
                "custom_families": {"Cognition": ["swe-2.1", "devin"]},
                "assistants": {
                    "rev-cog": {
                        "id": "rev-cog",
                        "uid": "ai-rev-cog",
                        "name": "RevCog",
                        "family": "Cognition",
                        "source": "primary-src",
                        "aliases": ["RevCog"],
                        "prompt_fallback": {"agent": "pi", "model": "devin/swe-2.1", "effort": "high"},
                        "fallbacks": [
                            {"source": "backup-gateway", "agent": "pi", "model": "backup/swe-2.1", "effort": "medium"}
                        ],
                    }
                },
                "default_order": {"code_and_analysis": ["rev-cog"], "prose_and_report": ["rev-cog"]},
            }

        bad_mutations = [
            ("fb_cf_model", lambda c: c["assistants"]["rev-cog"]["fallbacks"][0].__setitem__("model", "backup/sw\u200be-2.1"), ["--fallback-source", "backup-gateway"]),
            ("fb_cf_agent", lambda c: c["assistants"]["rev-cog"]["fallbacks"][0].__setitem__("agent", "UNKNOWN\u200b"), ["--fallback-source", "backup-gateway"]),
            ("fb_ws_agent", lambda c: c["assistants"]["rev-cog"]["fallbacks"][0].__setitem__("agent", "   "), ["--fallback-source", "backup-gateway"]),
            ("pri_cf_model", lambda c: c["assistants"]["rev-cog"]["prompt_fallback"].__setitem__("model", "devin/sw\u200be-2.1"), []),
            ("pri_cf_agent", lambda c: c["assistants"]["rev-cog"]["prompt_fallback"].__setitem__("agent", "UNKNOWN\u200b"), []),
            ("pri_ws_agent", lambda c: c["assistants"]["rev-cog"]["prompt_fallback"].__setitem__("agent", "   "), []),
            ("cf_family", lambda c: c["assistants"]["rev-cog"].__setitem__("family", "Cognit\u200bion"), []),
            ("malicious_at_unknown_alias", lambda c: c["assistants"]["rev-cog"].__setitem__("aliases", ["@UNKNOWN", "RevCog"]), []),
            ("malicious_wrapped_bracket_unknown_alias", lambda c: c["assistants"]["rev-cog"].__setitem__("aliases", ["【@UNKNOWN】", "RevCog"]), []),
            ("malicious_wrapped_backtick_unknown_alias", lambda c: c["assistants"]["rev-cog"].__setitem__("aliases", ["`@UNKNOWN`", "RevCog"]), []),
            ("malicious_wrapped_paren_unknown_alias", lambda c: c["assistants"]["rev-cog"].__setitem__("aliases", ["(@UNKNOWN)", "RevCog"]), []),
            ("malicious_wrapped_double_at_unknown_alias", lambda c: c["assistants"]["rev-cog"].__setitem__("aliases", ["@@【@UNKNOWN】", "RevCog"]), []),
        ]
        for label, mutate, extra_flags in bad_mutations:
            cfg_data = _base_cfg()
            mutate(cfg_data)
            cfg_p = self.tmp / f"cfg_bad_{label}.json"
            cfg_p.write_text(json.dumps(cfg_data, ensure_ascii=False), encoding="utf-8", newline="\n")
            for mode_args in (["--mode", "mcp-lock"], ["--mode", "prompt"]):
                p = self.run_script(
                    TRIGGER_SCRIPT,
                    [
                        "--workspace", str(ws), "--card", "TR3C",
                        "--reviewer", "rev-cog",
                        "--config", str(cfg_p), "--state-path", str(state_path),
                        "--mirasim-cmd", str(self.mock_cli),
                        "--skip-check", *extra_flags, *mode_args,
                    ],
                )
                self.assertNotEqual(p.returncode, 0, msg=f"{label} {mode_args} must be blocked: {p.stdout}")
                self.assertIn("[BLOCKED]", p.stderr + p.stdout, msg=f"{label} {mode_args}: {p.stderr}\n{p.stdout}")
                self.assertNotIn("mcp_payload", p.stdout)
                self.assertFalse(state_path.exists(), msg=f"{label} created lock file")
                self.assertEqual(self.read_mock_calls(), [], msg=f"{label} made unexpected host calls")

        # Direct unit check: trigger_review.norm_reviewer hard-blocks UNKNOWN variants even with injected alias
        tr_mod = self.load_module(TRIGGER_SCRIPT, "trigger_review_r3_norm")
        poisoned_cfg = {
            "aliases": {
                "unknown": "rev-cog",
                "@unknown": "rev-cog",
                "【@unknown】": "rev-cog",
                "rev-cog": "rev-cog",
            }
        }
        for bad_tok in (
            "UNKNOWN", "@UNKNOWN", "UNKNOWN\u200b", "ＵＮＫＮＯＷＮ", "@ＵＮＫＮＯＷＮ", "   ", "@@UNKNOWN",
            "【@UNKNOWN】", "`@UNKNOWN`", "(@UNKNOWN)", '"@UNKNOWN"', "@@【@UNKNOWN】", "【 @ ＵＮＫＮＯＷＮ 】", "【@UNKNOWN\u200b】", "【@】",
        ):
            with self.assertRaises(SystemExit) as cm:
                tr_mod.norm_reviewer(bad_tok, poisoned_cfg)
            self.assertIn("[BLOCKED]", str(cm.exception), msg=f"norm_reviewer({bad_tok!r}) should emit [BLOCKED]")
        self.assertEqual(tr_mod.norm_reviewer("@rev-cog", poisoned_cfg), "rev-cog")
        self.assertEqual(tr_mod.norm_reviewer("【@rev-cog】", poisoned_cfg), "rev-cog")
        self.assertEqual(tr_mod.norm_reviewer("`@rev-cog`", poisoned_cfg), "rev-cog")

    def test_r3_p1_v1_sources_dual_insurance_load_when_fallbacks_empty(self) -> None:
        tr_mod = self.load_module(TRIGGER_SCRIPT, "trigger_review_r3_v1dual")
        cfg_p = self.tmp / "cfg_v1_dual.json"
        cfg_p.write_text(json.dumps({
            "version": 1,
            "default_port": 4970,
            "assistants": {
                "gpt-rev": {
                    "id": "gpt-rev",
                    "uid": "ai-gpt-rev",
                    "name": "GptRev",
                    "family": "OpenAI",
                    "prompt_fallback": {"agent": "pi", "model": "gpt-6.2-sol", "effort": "high"},
                    "fallbacks": [],
                    "sources": [
                        {"name": "a", "agent": "pi", "model": "gpt-6.2-sol", "effort": "high"},
                        {"name": "b", "agent": "codex", "model": "gpt-6.2-sol", "effort": "medium"},
                    ],
                }
            },
        }, ensure_ascii=False), encoding="utf-8", newline="\n")
        loaded = tr_mod.load_config(cfg_p)
        rev = loaded["assistants"]["gpt-rev"]
        self.assertEqual(rev["prompt_fallback"]["effort"], "high")
        self.assertEqual([fb["source"] for fb in rev["fallbacks"]], ["a", "b"])
        self.assertEqual(rev["fallbacks"][1]["agent"], "codex")

        # When prompt_fallback has no agent/assistant, sources[0] populates primary & sources[1:] become fallbacks
        cfg_p2 = self.tmp / "cfg_v1_dual_nopf.json"
        cfg_p2.write_text(json.dumps({
            "version": 1,
            "default_port": 4970,
            "assistants": {
                "gpt-rev": {
                    "id": "gpt-rev",
                    "uid": "ai-gpt-rev",
                    "name": "GptRev",
                    "family": "OpenAI",
                    "fallbacks": [],
                    "sources": [
                        {"name": "a", "agent": "pi", "model": "gpt-6.2-sol", "effort": "high"},
                        {"name": "b", "agent": "codex", "model": "gpt-6.2-sol", "effort": "medium"},
                    ],
                }
            },
        }, ensure_ascii=False), encoding="utf-8", newline="\n")
        loaded2 = tr_mod.load_config(cfg_p2)
        rev2 = loaded2["assistants"]["gpt-rev"]
        self.assertEqual(rev2["source"], "a")
        self.assertEqual(rev2["prompt_fallback"]["effort"], "high")
        self.assertEqual([fb["source"] for fb in rev2["fallbacks"]], ["b"])

        # Non-list fallbacks still raises SystemExit
        cfg_bad = self.tmp / "cfg_v1_bad_fb.json"
        cfg_bad.write_text(json.dumps({
            "version": 1,
            "assistants": {
                "gpt-rev": {
                    "id": "gpt-rev",
                    "uid": "ai-gpt-rev",
                    "name": "GptRev",
                    "family": "OpenAI",
                    "fallbacks": "not-a-list",
                }
            },
        }, ensure_ascii=False), encoding="utf-8", newline="\n")
        with self.assertRaises(SystemExit):
            tr_mod.load_config(cfg_bad)

    def test_r4_p1_trigger_review_blocks_mutated_agent_model_whitespace_and_unknown(self) -> None:
        ws = self.tmp / "ws_r4_mutated_delivery"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        (ws / "文档" / "任务卡" / "TR4M_work.md").write_text(
            make_card_text(card_id="TR4M", status="🟡待复核"),
            encoding="utf-8",
            newline="\n",
        )
        state_path = self.state_dir / "st_r4_mutated.json"
        lock_dir = self.state_dir / "locks_r4_mutated"

        def _base_cfg() -> dict:
            return {
                "version": 2,
                "default_port": 4970,
                "custom_families": {"Cognition": ["swe-2.1", "devin"]},
                "assistants": {
                    "rev-cog": {
                        "id": "rev-cog",
                        "uid": "ai-rev-cog",
                        "name": "RevCog",
                        "family": "Cognition",
                        "source": "primary-src",
                        "aliases": ["RevCog"],
                        "prompt_fallback": {"agent": "pi", "model": "devin/swe-2.1", "effort": "high"},
                        "fallbacks": [
                            {"source": "backup-gateway", "agent": "pi", "model": "backup/swe-2.1", "effort": "medium"}
                        ],
                    }
                },
                "default_order": {"code_and_analysis": ["rev-cog"], "prose_and_report": ["rev-cog"]},
            }

        mutations = [
            ("fb_agent_at_unknown", lambda c: c["assistants"]["rev-cog"]["fallbacks"][0].__setitem__("agent", "@UNKNOWN"), ["--fallback-source", "backup-gateway"]),
            ("fb_agent_ascii_space", lambda c: c["assistants"]["rev-cog"]["fallbacks"][0].__setitem__("agent", "p i"), ["--fallback-source", "backup-gateway"]),
            ("fb_agent_ideographic_space", lambda c: c["assistants"]["rev-cog"]["fallbacks"][0].__setitem__("agent", "p\u3000i"), ["--fallback-source", "backup-gateway"]),
            ("fb_model_internal_space", lambda c: c["assistants"]["rev-cog"]["fallbacks"][0].__setitem__("model", "backup/ swe-2.1"), ["--fallback-source", "backup-gateway"]),
            ("fb_model_at_unknown", lambda c: c["assistants"]["rev-cog"]["fallbacks"][0].__setitem__("model", "@UNKNOWN"), ["--fallback-source", "backup-gateway"]),
            ("pri_agent_at_unknown", lambda c: c["assistants"]["rev-cog"]["prompt_fallback"].__setitem__("agent", "@UNKNOWN"), []),
            ("pri_agent_ascii_space", lambda c: c["assistants"]["rev-cog"]["prompt_fallback"].__setitem__("agent", "p i"), []),
            ("pri_agent_ideographic_space", lambda c: c["assistants"]["rev-cog"]["prompt_fallback"].__setitem__("agent", "p\u3000i"), []),
            ("pri_model_internal_space", lambda c: c["assistants"]["rev-cog"]["prompt_fallback"].__setitem__("model", "backup/ swe-2.1"), []),
            ("pri_model_at_unknown", lambda c: c["assistants"]["rev-cog"]["prompt_fallback"].__setitem__("model", "@UNKNOWN"), []),
        ]

        for label, mutate, extra_flags in mutations:
            cfg_data = _base_cfg()
            mutate(cfg_data)
            cfg_p = self.tmp / f"cfg_r4_mut_{label}.json"
            cfg_p.write_text(json.dumps(cfg_data, ensure_ascii=False), encoding="utf-8", newline="\n")
            for mode_args in (["--mode", "mcp-lock"], ["--mode", "prompt"]):
                p = self.run_script(
                    TRIGGER_SCRIPT,
                    [
                        "--workspace", str(ws), "--card", "TR4M",
                        "--reviewer", "rev-cog",
                        "--config", str(cfg_p),
                        "--state-path", str(state_path),
                        "--lock-dir", str(lock_dir),
                        "--mirasim-cmd", str(self.mock_cli),
                        "--skip-check", *extra_flags, *mode_args,
                    ],
                )
                self.assertNotEqual(p.returncode, 0, msg=f"R4 mutation {label} {mode_args} must fail closed: {p.stdout}")
                self.assertIn("[BLOCKED]", p.stderr + p.stdout, msg=f"R4 mutation {label}: {p.stderr}\n{p.stdout}")
                self.assertNotIn("mcp_payload", p.stdout, msg=f"R4 mutation {label} leaked mcp_payload")
                self.assertFalse(state_path.exists(), msg=f"R4 mutation {label} created state ledger")
                self.assertFalse(lock_dir.exists() and any(lock_dir.iterdir()), msg=f"R4 mutation {label} created lock")
                self.assertEqual(self.read_mock_calls(), [], msg=f"R4 mutation {label} made host call")

    def test_r5_load_config_forbid_unknown_rejects_primary_and_fallback_models(self) -> None:
        ws = self.tmp / "ws_r5_forbid_unknown"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        (ws / "文档" / "任务卡" / "TR5_work.md").write_text(
            make_card_text(card_id="TR5", status="🟡待复核"),
            encoding="utf-8",
            newline="\n",
        )
        state_path = self.state_dir / "st_r5_forbid_unknown.json"
        lock_dir = self.state_dir / "locks_r5_forbid_unknown"

        def _base_cfg() -> dict:
            return {
                "version": 2,
                "default_port": 4970,
                "assistants": {
                    "rev-oa": {
                        "id": "rev-oa",
                        "uid": "ai-rev-oa",
                        "name": "RevOA",
                        "family": "OpenAI",
                        "source": "primary-src",
                        "aliases": ["RevOA"],
                        "prompt_fallback": {"agent": "pi", "model": "gpt-6.2-sol", "effort": "high"},
                        "fallbacks": [
                            {"source": "backup-gateway", "agent": "pi", "model": "backup/gpt-6.2-sol", "effort": "medium"}
                        ],
                    }
                },
                "default_order": {"code_and_analysis": ["rev-oa"], "prose_and_report": ["rev-oa"]},
            }

        bad_models = [
            ("at_unknown", "@UNKNOWN"),
            ("fullwidth_unknown", "＠ＵＮＫＮＯＷＮ"),
            ("wrapped_unknown", "(UNKNOWN)"),
            ("zwsp_cf", "gpt\u200b-6"),
            ("internal_space", "gpt 6"),
        ]

        # Reject on BOTH primary prompt_fallback.model AND fallbacks[0].model even when selecting normal primary source
        for target in ("primary", "fallback"):
            for label, bad_model in bad_models:
                cfg_data = _base_cfg()
                if target == "primary":
                    cfg_data["assistants"]["rev-oa"]["prompt_fallback"]["model"] = bad_model
                else:
                    cfg_data["assistants"]["rev-oa"]["fallbacks"][0]["model"] = bad_model
                cfg_p = self.tmp / f"cfg_r5_{target}_{label}.json"
                cfg_p.write_text(json.dumps(cfg_data, ensure_ascii=False), encoding="utf-8", newline="\n")
                for mode_args in (["--dry-run"], ["--mode", "mcp-lock"]):
                    if self.log_file.exists():
                        self.log_file.unlink()
                    p = self.run_script(
                        TRIGGER_SCRIPT,
                        [
                            "--workspace", str(ws), "--card", "TR5",
                            "--reviewer", "rev-oa",
                            "--config", str(cfg_p),
                            "--state-path", str(state_path),
                            "--lock-dir", str(lock_dir),
                            "--mirasim-cmd", str(self.mock_cli),
                            "--skip-check", *mode_args,
                        ],
                    )
                    self.assertNotEqual(
                        p.returncode, 0,
                        msg=f"R5 load_config must reject {target} model={bad_model!r} ({mode_args}): {p.stdout}",
                    )
                    self.assertNotIn("mcp_payload", p.stdout, msg=f"R5 {target}/{label} leaked mcp_payload")
                    self.assertFalse(state_path.exists(), msg=f"R5 {target}/{label} created state ledger")
                    self.assertFalse(lock_dir.exists() and any(lock_dir.iterdir()), msg=f"R5 {target}/{label} created lock")
                    self.assertEqual(self.read_mock_calls(), [], msg=f"R5 {target}/{label} made host call")

        # Positive control: clean primary and fallback models pass --dry-run
        ok_cfg_p = self.tmp / "cfg_r5_ok.json"
        ok_cfg_p.write_text(json.dumps(_base_cfg(), ensure_ascii=False), encoding="utf-8", newline="\n")
        p_ok = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR5",
                "--reviewer", "rev-oa",
                "--config", str(ok_cfg_p),
                "--state-path", str(state_path),
                "--lock-dir", str(lock_dir),
                "--mirasim-cmd", str(self.mock_cli),
                "--skip-check", "--dry-run",
            ],
        )
        self.assertEqual(p_ok.returncode, 0, msg=p_ok.stdout + p_ok.stderr)


class TestDispatchExecutor(MirasimToolsTestBase):
    def _dry_run(self, ws: Path, card_id: str, extra: list[str] | None = None) -> subprocess.CompletedProcess:
        args = [
            "--workspace", str(ws),
            "--card", card_id,
            "--agent", "antigravity",
            "--model", "gemini-4-neon",
            "--effort", "high",
            "--state-dir", str(self.state_dir),
            "--mirasim-cmd", str(self.mock_cli),
            "--dry-run",
        ]
        if extra:
            args.extend(extra)
        return self.run_script(DISPATCH_SCRIPT, args)

    def test_dry_run_and_gates_g1_g2_g3_g4(self) -> None:
        # G2: non-⬜可派 card blocked
        ws_busy = self.make_workspace(card_id="T20", card_text=make_card_text(card_id="T20", status="⏳执行中"))
        self.assertNotEqual(self._dry_run(ws_busy, "T20").returncode, 0)

        ws = self.make_workspace(card_id="T21", card_text=make_card_text(card_id="T21", status="⬜可派"))
        # G3: ownOnly blocks --route platform
        p_route = self._dry_run(ws, "T21", ["--route", "platform"])
        self.assertNotEqual(p_route.returncode, 0)
        self.assertIn("ownOnly", p_route.stderr)

        # G4: non-Git blocks --worktree
        p_wt = self._dry_run(ws, "T21", ["--worktree"])
        self.assertNotEqual(p_wt.returncode, 0)
        self.assertIn("非 Git", p_wt.stderr)

        # Valid dry-run persists 128-bit nonce, writes NO ledger and NO locks
        p_ok = self._dry_run(ws, "T21")
        self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr)
        d = json.loads(p_ok.stdout)
        nonce = d["nonce"]
        self.assertEqual(len(nonce), 32)
        self.assertFalse((self.state_dir / "executor-dispatcher-state.json").exists())
        self.assertFalse((self.state_dir / "locks").exists())

        # G1: tampered card prompt after dry-run must be rejected
        card_file = ws / "文档" / "任务卡" / "T21_测试卡.md"
        orig = card_file.read_text(encoding="utf-8")
        card_file.write_text(orig.replace("完成测试任务", "篡改后的任务"), encoding="utf-8")
        p_tamp = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T21",
                "--confirm-nonce", nonce,
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_tamp.returncode, 0)
        self.assertIn("指纹已变更", p_tamp.stderr)
        card_file.write_text(orig, encoding="utf-8")

        # G1: genuine untampered expired nonce (--ttl 0) must be rejected as expired
        p_exp_dry = self._dry_run(ws, "T21", ["--ttl", "0"])
        self.assertEqual(p_exp_dry.returncode, 0, msg=p_exp_dry.stderr)
        exp_nonce = json.loads(p_exp_dry.stdout)["nonce"]
        p_exp = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T21",
                "--confirm-nonce", exp_nonce,
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_exp.returncode, 0)
        self.assertIn("过期", p_exp.stderr)

    def test_cli_dispatch_replay_block_and_card_mutex_lock(self) -> None:
        ws = self.make_workspace(card_id="T22", card_text=make_card_text(card_id="T22", status="⬜可派"))
        self.set_behavior({"prompt_session_key": "antigravity:live-t22"})

        # Dry-run 1 (Gemini) and Dry-run 2 (Claude) for the SAME card
        d1 = json.loads(self._dry_run(ws, "T22").stdout)
        p_dry2 = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T22",
                "--agent", "claude", "--model", "claude-opus-5-5",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
                "--dry-run",
            ],
        )
        self.assertEqual(p_dry2.returncode, 0, msg=p_dry2.stderr)
        d2 = json.loads(p_dry2.stdout)

        # Confirm #1 succeeds
        p_go = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T22",
                "--confirm-nonce", d1["nonce"],
                "--mode", "cli",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_go.returncode, 0, msg=p_go.stderr + p_go.stdout)
        res = json.loads(p_go.stdout)
        self.assertEqual(res["action"], "DISPATCHED")
        self.assertEqual(res["sessionKey"], "antigravity:live-t22")

        # Replay of nonce #1 blocked
        p_rep = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T22",
                "--confirm-nonce", d1["nonce"],
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_rep.returncode, 0)
        self.assertIn("已核销", p_rep.stderr)

        # Confirm #2 (same card, DIFFERENT model!) blocked by card-level mutex!
        p_other = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T22",
                "--confirm-nonce", d2["nonce"],
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_other.returncode, 0)
        self.assertIn("同卡已有活跃派发记录", p_other.stderr)

        # Void #1 -> allows clean re-dispatch with fresh nonce
        p_void = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--void", d1["fp"],
                "--reason", "switch model to claude",
                "--state-dir", str(self.state_dir),
            ],
        )
        self.assertEqual(p_void.returncode, 0, msg=p_void.stderr)
        self.assertEqual(json.loads(p_void.stdout)["action"], "VOIDED")

        # Fresh dry-run for Claude now succeeds!
        d3 = json.loads(
            self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "T22",
                    "--agent", "claude", "--model", "claude-opus-5-5",
                    "--state-dir", str(self.state_dir),
                    "--mirasim-cmd", str(self.mock_cli),
                    "--dry-run",
                ],
            ).stdout
        )
        p_go3 = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T22",
                "--confirm-nonce", d3["nonce"],
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_go3.returncode, 0, msg=p_go3.stderr)

    def test_concurrent_o_excl_race_only_one_winner(self) -> None:
        ws = self.make_workspace(card_id="T23", card_text=make_card_text(card_id="T23", status="⬜可派"))
        # Slow prompt ensures overlapping critical sections across 6 parallel subprocesses
        self.set_behavior({"prompt_delay_sec": 0.6})

        nonces = [json.loads(self._dry_run(ws, "T23").stdout)["nonce"] for _ in range(6)]

        def fire(n: str) -> subprocess.CompletedProcess:
            return self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "T23",
                    "--confirm-nonce", n,
                    "--mode", "cli",
                    "--state-dir", str(self.state_dir),
                    "--mirasim-cmd", str(self.mock_cli),
                ],
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(fire, nonces))

        winners = [r for r in results if r.returncode == 0 and '"DISPATCHED"' in r.stdout]
        self.assertEqual(len(winners), 1, msg=f"Expected exactly 1 winner, got {len(winners)}")

        prompt_calls = [c for c in self.read_mock_calls() if "prompt" in c["args"]]
        self.assertEqual(len(prompt_calls), 1, msg=f"Expected exactly 1 mock prompt call, got {len(prompt_calls)}")

    def test_mcp_lock_commit_fail_and_reconcile_three_ways_plus_orphan_lock(self) -> None:
        ws = self.make_workspace(card_id="T24", card_text=make_card_text(card_id="T24", status="⬜可派"))

        # 1. mcp-lock -> locks stay held -> --commit releases locks
        d1 = json.loads(self._dry_run(ws, "T24").stdout)
        p_lock = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T24",
                "--confirm-nonce", d1["nonce"],
                "--mode", "mcp-lock",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_lock.returncode, 0, msg=p_lock.stderr)
        lock_out = json.loads(p_lock.stdout)
        self.assertEqual(lock_out["action"], "LOCKED_FOR_MCP")
        self.assertTrue(Path(lock_out["card_lock"]).is_file())
        self.assertTrue(Path(lock_out["fp_lock"]).is_file())

        p_commit = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--commit", "--fp", d1["fp"], "--session-key", "antigravity:mcp-796ms",
                "--state-dir", str(self.state_dir),
            ],
        )
        self.assertEqual(p_commit.returncode, 0, msg=p_commit.stderr)
        self.assertFalse(Path(lock_out["card_lock"]).exists())
        self.assertFalse(Path(lock_out["fp_lock"]).exists())

        # Void it so we can test 3-way --reconcile on simulated dead-PID pending records
        self.run_script(
            DISPATCH_SCRIPT,
            ["--void", d1["fp"], "--reason", "test reconcile", "--state-dir", str(self.state_dir)],
        )

        # Simulate crashed pending record + locks with dead PID (999999) + orphan lock
        ledger_path = self.state_dir / "executor-dispatcher-state.json"
        locks_dir = self.state_dir / "locks"
        locks_dir.mkdir(parents=True, exist_ok=True)
        old_ts = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()

        def plant_crashed_pending(fp: str, card_key: str, client_ref: str) -> None:
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            ledger["records"][fp] = {
                "fp": fp, "card_key": card_key, "card_id": "T24",
                "card_path": str(ws / "文档" / "任务卡" / "T24_测试卡.md"),
                "workspace": str(ws), "agent": "antigravity",
                "client_ref": client_ref, "pid": 999999,
                "status": "pending", "sessionKey": None, "started_at": old_ts,
            }
            ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
            (locks_dir / f"dispatch_{fp}.lock").write_text(
                json.dumps({"fp": fp, "pid": 999999, "started_at": old_ts}), encoding="utf-8"
            )
            (locks_dir / f"card_{card_key}.lock").write_text(
                json.dumps({"fp": fp, "card_key": card_key, "pid": 999999, "started_at": old_ts}), encoding="utf-8"
            )

        # Branch A: Host unreachable -> stays pending & keeps locks
        plant_crashed_pending("fp_offline_0001", "ck_offline_0001", "ref-offline-1")
        self.set_behavior({"sessions_fail": True})
        r_off = json.loads(
            self.run_script(
                DISPATCH_SCRIPT,
                ["--reconcile", "--fp", "fp_offline_0001", "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli)],
            ).stdout
        )
        self.assertEqual(r_off["pending_results"][0]["outcome"], "host_unreachable_kept_pending")
        self.assertTrue((locks_dir / "dispatch_fp_offline_0001.lock").is_file())

        # Branch B: Live session found -> backfills sessionKey -> success + removes locks
        self.set_behavior({
            "sessions": [{
                "sessionKey": "antigravity:recovered-1",
                "agent": "antigravity",
                "workdir": str(ws),
                "preview": "[dispatch_ref:ref-offline-1] T24",
            }]
        })
        r_ok = json.loads(
            self.run_script(
                DISPATCH_SCRIPT,
                ["--reconcile", "--fp", "fp_offline_0001", "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli)],
            ).stdout
        )
        self.assertEqual(r_ok["pending_results"][0]["outcome"], "reconciled_success")
        self.assertEqual(r_ok["pending_results"][0]["sessionKey"], "antigravity:recovered-1")
        self.assertFalse((locks_dir / "dispatch_fp_offline_0001.lock").exists())

        # Branch C: Confirmed NO live session -> failure + removes locks + orphan-lock recovery
        plant_crashed_pending("fp_absent_0002", "ck_absent_0002", "ref-absent-2")
        orphan_file = locks_dir / "card_orphan99999999.lock"
        orphan_file.write_text(json.dumps({"fp": "nonexistent_fp", "pid": 999999, "started_at": old_ts}), encoding="utf-8")
        self.set_behavior({"sessions": []})
        r_no = json.loads(
            self.run_script(
                DISPATCH_SCRIPT,
                ["--reconcile", "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli)],
            ).stdout
        )
        outcomes = {x["fp"]: x["outcome"] for x in r_no["pending_results"]}
        self.assertEqual(outcomes["fp_absent_0002"], "reconciled_failure")
        reclaimed_names = [x["file"] for x in r_no["reclaimed_orphan_locks"]]
        self.assertIn("card_orphan99999999.lock", reclaimed_names)
        self.assertFalse(orphan_file.exists())

    def test_tampered_nonce_json_pending_card_lock_cli_failure_and_mcp_fail(self) -> None:
        ws = self.make_workspace(card_id="T25", card_text=make_card_text(card_id="T25", status="⬜可派"))

        # 1. Tamper model field inside <nonce>.json -> rejected at G1
        d_tamper = json.loads(self._dry_run(ws, "T25").stdout)
        cfile = self.state_dir / "dispatch-confirmations" / f"{d_tamper['nonce']}.json"
        cdata = json.loads(cfile.read_text(encoding="utf-8"))
        cdata["model"] = "gemini-4-carbon"
        cfile.write_text(json.dumps(cdata), encoding="utf-8")
        p_t = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--confirm-nonce", d_tamper["nonce"],
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_t.returncode, 0)
        self.assertIn("篡改", p_t.stderr)

        # 2. CLI startup failure -> ledger status=failure, locks released, card still ⬜可派
        self.set_behavior({"prompt_fail": True})
        d_fail = json.loads(self._dry_run(ws, "T25").stdout)
        p_f = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--confirm-nonce", d_fail["nonce"],
                "--mode", "cli",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_f.returncode, 0)
        st = json.loads(
            self.run_script(
                DISPATCH_SCRIPT,
                ["--status", "--card", "T25", "--state-dir", str(self.state_dir)],
            ).stdout
        )
        self.assertEqual(st["records"][d_fail["fp"]]["status"], "failure")
        self.assertEqual(st["active_locks"], [])
        self.assertIn("⬜可派", (ws / "文档" / "任务卡" / "T25_测试卡.md").read_text(encoding="utf-8"))

        # 3. mcp-lock holds card_<key>.lock -> blocks same-card different-model dispatch -> --fail releases locks
        self.set_behavior({})
        d_m1 = json.loads(self._dry_run(ws, "T25").stdout)
        d_m2 = json.loads(
            self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "T25",
                    "--agent", "claude", "--model", "claude-opus-5-5",
                    "--state-dir", str(self.state_dir),
                    "--mirasim-cmd", str(self.mock_cli),
                    "--dry-run",
                ],
            ).stdout
        )
        p_ml = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--confirm-nonce", d_m1["nonce"],
                "--mode", "mcp-lock",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_ml.returncode, 0, msg=p_ml.stderr)
        p_blocked = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--confirm-nonce", d_m2["nonce"],
                "--mode", "cli",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_blocked.returncode, 0)
        self.assertIn("卡级互斥锁已被占用", p_blocked.stderr)

        p_mf = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--fail", "--fp", d_m1["fp"], "--error", "simulated mcp error",
                "--state-dir", str(self.state_dir),
            ],
        )
        self.assertEqual(p_mf.returncode, 0, msg=p_mf.stderr)
        st2 = json.loads(
            self.run_script(
                DISPATCH_SCRIPT,
                ["--status", "--card", "T25", "--state-dir", str(self.state_dir)],
            ).stdout
        )
        self.assertEqual(st2["records"][d_m1["fp"]]["status"], "failure")
        self.assertEqual(st2["active_locks"], [])

    def test_r2_full_contract_hmac_sha_tamper_rejected(self) -> None:
        ws = self.make_workspace(card_id="T94", card_text=make_card_text(card_id="T94", status="⬜可派"))

        # D04: expired nonce with tampered expires_at extended into future MUST be rejected
        d_exp = json.loads(self._dry_run(ws, "T94", ["--ttl", "0"]).stdout)
        hmac_key_file = self.state_dir / "hmac.key"
        self.assertTrue(hmac_key_file.is_file(), msg="hmac.key must be auto-created in state_dir")
        self.assertEqual(len(hmac_key_file.read_text(encoding="utf-8").strip()), 64)

        cfile_exp = self.state_dir / "dispatch-confirmations" / f"{d_exp['nonce']}.json"
        cdata_exp = json.loads(cfile_exp.read_text(encoding="utf-8"))
        self.assertIn("contract_sha256", cdata_exp)
        self.assertIn("contract_hmac", cdata_exp)
        cdata_exp["expires_at"] = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        cfile_exp.write_text(json.dumps(cdata_exp), encoding="utf-8")

        p_d04 = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--confirm-nonce", d_exp["nonce"],
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_d04.returncode, 0, msg="Tampered expires_at extension MUST be rejected")
        self.assertIn("篡改", p_d04.stderr)

        # Even if attacker recomputes keyless contract_sha256, HMAC must still reject!
        import hashlib as _hl
        signed_fields = (
            "nonce", "fp", "card_key", "card_id", "card_path", "exec_prompt_sha",
            "workspace", "agent", "model", "effort", "route", "assistant",
            "worktree", "branch", "mode", "round", "issued_at", "created_at", "expires_at",
        )
        canon = json.dumps(
            {k: cdata_exp[k] for k in signed_fields},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        cdata_exp["contract_sha256"] = _hl.sha256(canon).hexdigest()
        cfile_exp.write_text(json.dumps(cdata_exp), encoding="utf-8")
        p_d04_rehash = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--confirm-nonce", d_exp["nonce"],
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_d04_rehash.returncode, 0, msg="HMAC must block forged SHA-256")
        self.assertIn("篡改", p_d04_rehash.stderr)

        # D05: tampering route (null -> platform), branch, worktree, or mode MUST be rejected
        for field, bad_val in (
            ("route", "platform"),
            ("branch", "evil-branch"),
            ("worktree", True),
            ("mode", "mcp-lock"),
        ):
            d_ok = json.loads(self._dry_run(ws, "T94").stdout)
            cf = self.state_dir / "dispatch-confirmations" / f"{d_ok['nonce']}.json"
            cd = json.loads(cf.read_text(encoding="utf-8"))
            cd[field] = bad_val
            cf.write_text(json.dumps(cd), encoding="utf-8")
            p_tam = self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--confirm-nonce", d_ok["nonce"],
                    "--state-dir", str(self.state_dir),
                    "--mirasim-cmd", str(self.mock_cli),
                ],
            )
            self.assertNotEqual(
                p_tam.returncode, 0, msg=f"Tampering contract field {field!r} MUST be rejected"
            )
            self.assertIn("篡改", p_tam.stderr)

        # Explicit --mode cli pinned at dry-run must reject --mode mcp-lock at confirm time
        d_pin = json.loads(self._dry_run(ws, "T94", ["--mode", "cli"]).stdout)
        p_mode_mis = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--confirm-nonce", d_pin["nonce"],
                "--mode", "mcp-lock",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_mode_mis.returncode, 0)
        self.assertIn("--mode", p_mode_mis.stderr)

    def test_r2_concurrent_multicard_dispatch_ledger_no_lost_records(self) -> None:
        # D14: concurrent dispatches for DIFFERENT cards sharing one ledger must NOT lose any record
        self.set_behavior({"prompt_delay_sec": 0.2})
        card_ids = ["T96", "T97", "T98", "T99"]
        ws_map = {
            cid: self.make_workspace(card_id=cid, card_text=make_card_text(card_id=cid, status="⬜可派"))
            for cid in card_ids
        }
        nonces = {}
        fps = {}
        for cid in card_ids:
            dr = self._dry_run(ws_map[cid], cid)
            self.assertEqual(dr.returncode, 0, msg=dr.stderr)
            d = json.loads(dr.stdout)
            nonces[cid] = d["nonce"]
            fps[cid] = d["fp"]

        def fire(cid: str) -> subprocess.CompletedProcess:
            return self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws_map[cid]),
                    "--card", cid,
                    "--confirm-nonce", nonces[cid],
                    "--mode", "cli",
                    "--state-dir", str(self.state_dir),
                    "--mirasim-cmd", str(self.mock_cli),
                ],
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(fire, card_ids))

        for cid, proc in zip(card_ids, results):
            self.assertEqual(proc.returncode, 0, msg=f"{cid} failed: {proc.stderr}\n{proc.stdout}")
            self.assertEqual(json.loads(proc.stdout)["action"], "DISPATCHED")

        ledger_path = self.state_dir / "executor-dispatcher-state.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        records = ledger.get("records", {})
        self.assertEqual(len(records), len(card_ids), msg=f"Lost dispatch records: {records}")
        for cid in card_ids:
            fp = fps[cid]
            self.assertIn(fp, records, msg=f"Missing {cid} ({fp}) in executor ledger")
            self.assertEqual(records[fp]["status"], "success")
            self.assertEqual(records[fp]["card_id"], cid)
        self.assertFalse(Path(f"{ledger_path}.lock").exists())

    def test_r2_mcp_lock_detached_hold_survives_early_reconcile_and_reclaims_after_ttl(self) -> None:
        # D13: mcp-lock pending + dual locks MUST survive immediate --reconcile within hold_ttl_sec
        ws = self.make_workspace(card_id="T95", card_text=make_card_text(card_id="T95", status="⬜可派"))
        self.set_behavior({"sessions": []})

        d = json.loads(self._dry_run(ws, "T95").stdout)
        p_lock = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T95",
                "--confirm-nonce", d["nonce"],
                "--mode", "mcp-lock",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_lock.returncode, 0, msg=p_lock.stderr)
        lock_out = json.loads(p_lock.stdout)
        self.assertTrue(lock_out["detached_hold"])
        self.assertEqual(lock_out["hold_ttl_sec"], 600)
        card_lock = Path(lock_out["card_lock"])
        fp_lock = Path(lock_out["fp_lock"])
        self.assertTrue(card_lock.is_file())
        self.assertTrue(fp_lock.is_file())

        # Immediate --reconcile (creator process has exited, sessions is empty): MUST NOT kill or remove locks!
        p_rec_early = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--reconcile",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_rec_early.returncode, 0, msg=p_rec_early.stderr)
        rec_early = json.loads(p_rec_early.stdout)
        self.assertEqual(rec_early["pending_results"][0]["outcome"], "detached_hold_active_skipped")
        self.assertTrue(card_lock.is_file(), msg="card lock must survive early reconcile during hold_ttl_sec")
        self.assertTrue(fp_lock.is_file(), msg="fp lock must survive early reconcile during hold_ttl_sec")

        ledger_path = self.state_dir / "executor-dispatcher-state.json"
        ledger_now = json.loads(ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(ledger_now["records"][d["fp"]]["status"], "pending")
        self.assertTrue(ledger_now["records"][d["fp"]]["detached_hold"])

        # After hold_ttl_sec expires and no matching live session exists -> --reconcile MUST reclaim!
        old_ts = (datetime.now(timezone.utc) - timedelta(seconds=700)).isoformat()
        ledger_now["records"][d["fp"]]["started_at"] = old_ts
        ledger_now["records"][d["fp"]]["hold_expires_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=100)
        ).isoformat()
        ledger_path.write_text(json.dumps(ledger_now, ensure_ascii=False, indent=2), encoding="utf-8")

        p_rec_late = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--reconcile",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_rec_late.returncode, 0, msg=p_rec_late.stderr)
        rec_late = json.loads(p_rec_late.stdout)
        self.assertEqual(rec_late["pending_results"][0]["outcome"], "reconciled_failure")
        self.assertFalse(card_lock.exists(), msg="expired detached hold card lock should be reclaimed")
        self.assertFalse(fp_lock.exists(), msg="expired detached hold fp lock should be reclaimed")
        ledger_after = json.loads(ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(ledger_after["records"][d["fp"]]["status"], "failure")

    def test_dispatch_swarm_auto_activate_and_optional_models(self) -> None:
        ws = self.make_workspace(card_id="TSWM", card_text=make_card_text(card_id="TSWM", status="⬜可派"))

        # 1) --swarm without --swarm-models: lets coordinator autonomously select suitable subagents
        p_dry = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TSWM",
                "--agent", "antigravity", "--model", "gemini-4-neon", "--effort", "high",
                "--swarm", "--mode", "mcp-lock", "--dry-run",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_dry.returncode, 0, msg=p_dry.stderr)
        dry = json.loads(p_dry.stdout)
        self.assertTrue(dry["contract"].get("swarm"))
        self.assertNotIn("swarm_models", dry["contract"])

        p_lock = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TSWM",
                "--confirm-nonce", dry["nonce"],
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_lock.returncode, 0, msg=p_lock.stderr)
        locked = json.loads(p_lock.stdout)
        prompt_text = locked["mcp_payload"]["args"]["prompt"]
        self.assertTrue(prompt_text.startswith("/swarm [dispatch_ref:"))
        self.assertIn("自主决定", prompt_text)
        self.assertNotIn("严禁纳入白名单外模型家族", prompt_text)

        # Void so we can test explicit --swarm-models and mismatch guard
        p_void = self.run_script(
            DISPATCH_SCRIPT,
            ["--void", locked["fp"], "--reason", "test swarm_models", "--state-dir", str(self.state_dir)],
        )
        self.assertEqual(p_void.returncode, 0, msg=p_void.stderr)

        # 2) Non-antigravity + --swarm must be blocked
        p_bad_agent = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TSWM",
                "--agent", "codex", "--swarm", "--dry-run",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_bad_agent.returncode, 0)
        self.assertIn("antigravity", p_bad_agent.stderr)

        # 3) Explicit --swarm-models locked in contract and mismatch rejected
        p_dry2 = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TSWM",
                "--agent", "antigravity", "--model", "gemini-4-neon", "--effort", "high",
                "--swarm", "--swarm-models", "gemini-4-neon-high,gemini-4-carbon-medium",
                "--mode", "mcp-lock", "--dry-run",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_dry2.returncode, 0, msg=p_dry2.stderr)
        dry2 = json.loads(p_dry2.stdout)
        self.assertEqual(
            dry2["contract"].get("swarm_models"),
            ["gemini-4-neon-high", "gemini-4-carbon-medium"],
        )

        p_mismatch = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TSWM",
                "--confirm-nonce", dry2["nonce"],
                "--swarm-models", "gemini-4-neon-high",
                "--state-dir", str(self.state_dir),
                "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_mismatch.returncode, 0)
        self.assertIn("--swarm-models", p_mismatch.stderr)

    def test_v060_rework_loop_status_bounds_grant_and_report_extraction(self) -> None:
        ws = self.make_workspace(card_id="TRW1", card_text=make_card_text(card_id="TRW1", status="⬜可派"))
        card_file = ws / "文档" / "任务卡" / "TRW1_测试卡.md"

        # 1. Round 1 without rework budget -> auto-rework MUST hard-block (rc!=0, ok=False)
        d1 = json.loads(self._dry_run(ws, "TRW1", ["--mode", "mcp-lock"]).stdout)
        self.assertFalse(d1["rework_policy"]["auto_rework_authorized"])
        c1 = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRW1",
                "--confirm-nonce", d1["nonce"],
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--commit", "--fp", c1["fp"], "--session-key", "antigravity:trw1-r1", "--state-dir", str(self.state_dir)],
        ).returncode, 0)

        # Card moves to 🔵待收口 after review NEEDS_FIX
        card_file.write_text(make_card_text(card_id="TRW1", status="🔵待收口（复核NEEDS_FIX）"), encoding="utf-8", newline="\n")

        p_unauth = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRW1", "--auto-rework",
                "--parent-fp", c1["fp"], "--rework-note", "fix issue",
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_unauth.returncode, 0)
        self.assertFalse(json.loads(p_unauth.stdout)["ok"])
        self.assertEqual(json.loads(p_unauth.stdout)["action"], "REWORK_UNAUTHORIZED")

        # Self-authorization on --auto-rework MUST hard-block
        p_self = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRW1", "--auto-rework",
                "--parent-fp", c1["fp"], "--max-rework-rounds", "5", "--rework-note", "self-grant",
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_self.returncode, 0)
        self.assertFalse(json.loads(p_self.stdout)["ok"])

        # Mid-flight --grant-rework with max 2 rounds + future deadline
        future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        p_grant = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--grant-rework", "--fp", c1["fp"],
                "--max-rework-rounds", "2", "--rework-until", future_iso,
                "--reason", "user approved 2 rework rounds",
                "--state-dir", str(self.state_dir),
            ],
        )
        self.assertEqual(p_grant.returncode, 0, msg=p_grant.stderr)
        self.assertEqual(json.loads(p_grant.stdout)["action"], "REWORK_AUTHORIZED")

        # Review report with ## 会出错 containing fenced heading, control chars, ANSI, and >1200 chars
        report = ws / "文档" / "TRW1_r1_review.md"
        report.write_text(
            "# 独立复核\n\n## 会出错\n\n"
            "1. 首要阻断缺陷\n"
            "```md\n## 代码块假标题\n```\n"
            + ("2. 越界数据\x00\x07\x1b[31mERR\x1b[0m；" * 120)
            + "\n\n## 建议\n\n不应被摘入的建议节。\n\nNEEDS_FIX\n",
            encoding="utf-8",
            newline="\n",
        )

        # Auto-rework R2 on 🔵待收口 with --review-report only -> auto-extracts ## 会出错
        p_r2 = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRW1", "--auto-rework",
                "--parent-fp", c1["fp"], "--review-report", str(report),
                "--mode", "mcp-lock", "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_r2.returncode, 0, msg=p_r2.stderr + p_r2.stdout)
        r2 = json.loads(p_r2.stdout)
        self.assertEqual(r2["round"], 2)
        self.assertEqual(r2["rework_index"], 1)
        r2_prompt = r2["mcp_payload"]["args"]["prompt"]
        self.assertIn("首要阻断缺陷", r2_prompt)
        self.assertIn("## 代码块假标题", r2_prompt)
        self.assertNotIn("不应被摘入的建议节", r2_prompt)
        self.assertNotIn("\x00", r2_prompt)
        self.assertNotIn("\x1b", r2_prompt)
        self.assertIn("已安全截断", r2_prompt)

        ledger = json.loads((self.state_dir / "executor-dispatcher-state.json").read_text(encoding="utf-8"))
        self.assertEqual(ledger["records"][c1["fp"]]["status"], "superseded")
        self.assertLessEqual(len(ledger["records"][r2["fp"]]["rework_note"]), 1200)
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--commit", "--fp", r2["fp"], "--session-key", "antigravity:trw1-r2", "--state-dir", str(self.state_dir)],
        ).returncode, 0)

        # Blocked rework statuses MUST be rejected
        for bad_st in ("⏳执行中", "✅已收口", "🗄️作废", "🟠待裁定", "⏸️暂缓", "🔵待收口 / ✅已收口"):
            card_file.write_text(make_card_text(card_id="TRW1", status=bad_st), encoding="utf-8", newline="\n")
            p_blk = self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TRW1", "--auto-rework",
                    "--parent-fp", r2["fp"], "--rework-note", "should block",
                    "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
                ],
            )
            self.assertNotEqual(p_blk.returncode, 0, msg=f"Status {bad_st!r} should be blocked")
            self.assertFalse(json.loads(p_blk.stdout)["ok"])

        # Allowed rework statuses MUST pass --dry-run --rework
        for ok_st in ("🔵待收口", "🟡待复核", "⛔退回", "⬜可派"):
            card_file.write_text(make_card_text(card_id="TRW1", status=ok_st), encoding="utf-8", newline="\n")
            p_ok = self._dry_run(ws, "TRW1", ["--rework"])
            self.assertEqual(p_ok.returncode, 0, msg=f"Status {ok_st!r} should pass --rework: {p_ok.stderr}")

        # Missing ## 会出错 report handled cleanly -> R3 succeeds (rework_index=2 == cap)
        no_issue_report = ws / "文档" / "TRW1_no_issues.md"
        no_issue_report.write_text("# 复核\n\n## 建议\n\n仅建议。\n", encoding="utf-8", newline="\n")
        card_file.write_text(make_card_text(card_id="TRW1", status="⛔退回"), encoding="utf-8", newline="\n")
        p_r3 = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRW1", "--auto-rework",
                "--parent-fp", r2["fp"], "--review-report", str(no_issue_report),
                "--mode", "cli", "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_r3.returncode, 0, msg=p_r3.stderr + p_r3.stdout)
        r3 = json.loads(p_r3.stdout)
        self.assertEqual(r3["round"], 3)

        # R4 exceeds max_rework_rounds=2 -> hard-block (rc!=0, ok=False)
        p_r4 = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRW1", "--auto-rework",
                "--parent-fp", r3["fp"], "--rework-note", "exceed cap",
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_r4.returncode, 0)
        self.assertFalse(json.loads(p_r4.stdout)["ok"])
        self.assertEqual(json.loads(p_r4.stdout)["action"], "REWORK_ROUND_LIMIT_EXCEEDED")

        # Expired --rework-until -> hard-block (rc!=0, ok=False)
        past_iso = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--grant-rework", "--fp", r3["fp"], "--max-rework-rounds", "5", "--rework-until", past_iso,
                "--reason", "expired deadline check", "--state-dir", str(self.state_dir),
            ],
        ).returncode, 0)
        p_exp = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRW1", "--auto-rework",
                "--parent-fp", r3["fp"], "--rework-note", "past deadline",
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_exp.returncode, 0)
        self.assertFalse(json.loads(p_exp.stdout)["ok"])
        self.assertEqual(json.loads(p_exp.stdout)["action"], "REWORK_DEADLINE_EXCEEDED")

    def test_v060_mcp_lock_new_worktree_object_schema(self) -> None:
        git_ws = self.make_workspace(card_id="TWT1", card_text=make_card_text(card_id="TWT1", status="⬜可派"))
        subprocess.run(["git", "init"], cwd=str(git_ws), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(git_ws), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=str(git_ws), check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=str(git_ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(git_ws), check=True, capture_output=True)

        # Without --branch -> newWorktree == {} (object, NOT boolean True)
        d1 = json.loads(self._dry_run(git_ws, "TWT1", ["--worktree", "--mode", "mcp-lock"]).stdout)
        c1 = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(git_ws), "--card", "TWT1",
                "--confirm-nonce", d1["nonce"],
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        nw1 = c1["mcp_payload"]["args"]["newWorktree"]
        self.assertIsInstance(nw1, dict)
        self.assertEqual(nw1, {})

        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--void", c1["fp"], "--reason", "test branch worktree", "--state-dir", str(self.state_dir)],
        ).returncode, 0)

        # With --branch feat/x -> newWorktree == {"branch": "feat/x"}
        d2 = json.loads(self._dry_run(git_ws, "TWT1", ["--worktree", "--branch", "feat/x", "--mode", "mcp-lock"]).stdout)
        c2 = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(git_ws), "--card", "TWT1",
                "--confirm-nonce", d2["nonce"],
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        nw2 = c2["mcp_payload"]["args"]["newWorktree"]
        self.assertIsInstance(nw2, dict)
        self.assertEqual(nw2, {"branch": "feat/x"})

    def test_v060_reconcile_match_live_session_workdir_raw_cref_and_ambiguity(self) -> None:
        ws = self.make_workspace(card_id="TMR1", card_text=make_card_text(card_id="TMR1", status="⬜可派"))
        other_ws = self.tmp / "other_ws_tmr1"
        other_ws.mkdir(parents=True)

        d1 = json.loads(self._dry_run(ws, "TMR1", ["--mode", "mcp-lock"]).stdout)
        lk1 = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TMR1",
                "--confirm-nonce", d1["nonce"],
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        fp = lk1["fp"]
        ref = lk1["client_ref"]

        # Wrong workdir, missing workdir, whitespace-padded clientRef, mismatched clientRef with preview tag -> ALL rejected
        self.set_behavior({
            "sessions": [
                {"sessionKey": "antigravity:wrong-ws", "agent": "antigravity", "workdir": str(other_ws), "clientRef": ref},
                {"sessionKey": "antigravity:missing-ws", "agent": "antigravity", "clientRef": ref},
                {"sessionKey": "antigravity:pad-lead", "agent": "antigravity", "workdir": str(ws), "clientRef": f" {ref}", "preview": f"[dispatch_ref:{ref}]"},
                {"sessionKey": "antigravity:pad-trail", "agent": "antigravity", "workdir": str(ws), "clientRef": f"{ref} ", "preview": f"[dispatch_ref:{ref}]"},
                {"sessionKey": "antigravity:other-cref", "agent": "antigravity", "workdir": str(ws), "clientRef": "other-ref", "preview": f"[dispatch_ref:{ref}]"},
            ]
        })
        r_fail = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--reconcile", "--force-reconcile", "--fp", fp,
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        self.assertEqual(r_fail["pending_results"][0]["outcome"], "reconciled_failure")

        # Re-lock and test P1 ambiguity -> ambiguous_live_sessions keeps pending & both locks
        d2 = json.loads(self._dry_run(ws, "TMR1", ["--mode", "mcp-lock"]).stdout)
        lk2 = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TMR1",
                "--confirm-nonce", d2["nonce"],
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        ref2 = lk2["client_ref"]

        self.set_behavior({
            "sessions": [
                {"sessionKey": "antigravity:p1-a", "agent": "antigravity", "workdir": str(ws), "clientRef": ref2},
                {"sessionKey": "antigravity:p1-b", "agent": "antigravity", "workdir": str(ws), "clientRef": ref2},
            ]
        })
        r_amb = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--reconcile", "--force-reconcile", "--fp", fp,
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        self.assertEqual(r_amb["pending_results"][0]["outcome"], "ambiguous_live_sessions")
        self.assertEqual(set(r_amb["pending_results"][0]["matched_session_keys"]), {"antigravity:p1-a", "antigravity:p1-b"})
        self.assertTrue(Path(lk2["card_lock"]).is_file())
        self.assertTrue(Path(lk2["fp_lock"]).is_file())

        # P1 takes strict precedence over P2 (1 P1 + 1 P2 -> P1 wins cleanly)
        self.set_behavior({
            "sessions": [
                {"sessionKey": "antigravity:p1-only", "agent": "antigravity", "workdir": str(ws), "clientRef": ref2},
                {"sessionKey": "antigravity:p2-lower", "agent": "antigravity", "workdir": str(ws), "preview": f"[dispatch_ref:{ref2}]"},
            ]
        })
        r_p1 = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--reconcile", "--force-reconcile", "--fp", fp,
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        self.assertEqual(r_p1["pending_results"][0]["outcome"], "reconciled_success")
        self.assertEqual(r_p1["pending_results"][0]["sessionKey"], "antigravity:p1-only")

    def test_v060_dispatch_mapped_drive_preservation_expand_unc_and_v054_compat(self) -> None:
        mod = self.load_module(DISPATCH_SCRIPT, "dispatch_executor_v060_mod")

        # 1. Simulated Windows mapped drive X:\proj -> \\nas\share\proj
        orig_resolve = Path.resolve

        def fake_resolve(self_p: Path, strict: bool = False) -> Path:
            s = str(self_p)
            if s.upper().startswith("X:\\PROJ"):
                return Path(r"\\nas\share\proj" + s[7:])
            return orig_resolve(self_p, strict=strict)

        with mock.patch.object(Path, "resolve", fake_resolve):
            self.assertTrue(str(mod.display_path(r"X:\proj\sub", expand_unc=False)).upper().startswith("X:\\PROJ"))
            self.assertTrue(str(mod.display_path(r"X:\proj\sub", expand_unc=True)).startswith(r"\\nas\share\proj"))
            k1, fp1 = mod.compute_keys(Path(r"X:\proj\文档\任务卡\T1.md"), "sha", "antigravity", "m", "high", None, 1)
            k2, fp2 = mod.compute_keys(Path(r"\\nas\share\proj\文档\任务卡\T1.md"), "sha", "antigravity", "m", "high", None, 1)
            self.assertEqual((k1, fp1), (k2, fp2))
            mk, amb = mod._match_live_session(
                {"client_ref": "ref-map-1", "agent": "antigravity", "workspace": r"X:\proj"},
                [{"sessionKey": "antigravity:nas-live", "agent": "antigravity", "workdir": r"\\nas\share\proj", "clientRef": "ref-map-1"}],
            )
            self.assertEqual((mk, amb), ("antigravity:nas-live", []))

        # 2. Real directory junction/symlink test + --expand-unc
        real_ws = self.make_workspace(card_id="TJD1", card_text=make_card_text(card_id="TJD1", status="⬜可派"))
        alias_ws = self.tmp / "alias_ws_dispatch"
        if self.make_dir_alias(alias_ws, real_ws):
            d_alias = json.loads(self._dry_run(alias_ws, "TJD1", ["--mode", "mcp-lock"]).stdout)
            d_real = json.loads(self._dry_run(real_ws, "TJD1", ["--mode", "mcp-lock"]).stdout)
            self.assertEqual(d_alias["contract"]["workspace"], str(alias_ws))
            self.assertEqual(d_alias["contract"]["workspace_canonical"], str(real_ws.resolve()))
            self.assertEqual((d_alias["fp"], d_alias["card_key"]), (d_real["fp"], d_real["card_key"]))

            lk = json.loads(self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(alias_ws), "--card", "TJD1",
                    "--confirm-nonce", d_alias["nonce"],
                    "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
                ],
            ).stdout)
            self.assertEqual(lk["mcp_payload"]["args"]["workdir"], str(alias_ws))
            self.assertIn(str(alias_ws), lk["mcp_payload"]["args"]["prompt"])

            d_exp = json.loads(self._dry_run(alias_ws, "TJD1", ["--expand-unc"]).stdout)
            self.assertEqual(d_exp["contract"]["workspace"], str(real_ws.resolve()))
            self.assertEqual(self.run_script(
                DISPATCH_SCRIPT,
                ["--fail", "--fp", lk["fp"], "--error", "clear", "--state-dir", str(self.state_dir)],
            ).returncode, 0)

        # 3. Old v0.5.4 contract (lacking workspace_canonical / card_path_canonical) confirms cleanly
        card_p = real_ws / "文档" / "任务卡" / "TJD1_测试卡.md"
        _, _, psha = mod.validate_card_dispatchable(card_p)
        ck, fp = mod.compute_keys(card_p, psha, "antigravity", "gemini-4-neon", "high", None, 1)
        old_nonce = "b" * 32
        now = datetime.now(timezone.utc)
        old_contract = {
            "nonce": old_nonce,
            "fp": fp,
            "card_key": ck,
            "card_id": "TJD1",
            "card_path": str(card_p.resolve()),
            "exec_prompt_sha": psha,
            "workspace": str(real_ws.resolve()),
            "agent": "antigravity",
            "model": "gemini-4-neon",
            "effort": "high",
            "route": None,
            "assistant": None,
            "worktree": False,
            "branch": None,
            "mode": "mcp-lock",
            "round": 1,
            "issued_at": now.isoformat(),
            "created_at": now.isoformat(),
            "expires_at": (now + timedelta(minutes=10)).isoformat(),
            "used": False,
            "used_at": None,
        }
        hkey = mod.get_or_create_hmac_key(self.state_dir / "hmac.key")
        c_sha, c_hmac = mod.compute_contract_integrity(old_contract, hkey)
        old_contract["contract_sha256"] = c_sha
        old_contract["contract_hmac"] = c_hmac
        conf_dir = self.state_dir / "dispatch-confirmations"
        conf_dir.mkdir(parents=True, exist_ok=True)
        (conf_dir / f"{old_nonce}.json").write_text(json.dumps(old_contract, ensure_ascii=False, indent=2), encoding="utf-8")

        p_old = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(real_ws), "--card", "TJD1",
                "--confirm-nonce", old_nonce,
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_old.returncode, 0, msg=f"v0.5.4 contract compat failed: {p_old.stderr}")

    def test_opensource_hygiene_lf_stdlib_and_no_auto_answer(self) -> None:
        hardcoded_path_re = re.compile(
            r"(?:[A-Za-z]:\\Users\\|profile:[0-9a-f]{8}-[0-9a-f]{4}-)", re.IGNORECASE
        )
        mirasim_files = [
            PACK_ROOT / "references" / "mirasim.md",
            Path(__file__).resolve(),
            *(sorted((PACK_ROOT / "assets" / "mirasim").rglob("*"))),
        ]
        for p in mirasim_files:
            if not p.is_file() or "__pycache__" in p.parts or ".pytest_cache" in p.parts:
                continue
            raw = p.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), msg=f"UTF-8 BOM detected in {p}")
            self.assertNotIn(b"\r\n", raw, msg=f"CRLF detected in {p}")
            text = raw.decode("utf-8")
            if p.resolve() != Path(__file__).resolve():
                self.assertIsNone(
                    hardcoded_path_re.search(text),
                    msg=f"Hardcoded user path or profile UUID detected in {p}",
                )

        # Verify zero automatic interaction approval and pure stdlib imports in all 4 Mirasim tools
        stdlib_names = set(sys.stdlib_module_names)
        for script in (TRIGGER_SCRIPT, DISPATCH_SCRIPT, MANAGE_REVIEWERS_SCRIPT, MANAGE_SESSIONS_SCRIPT):
            src = script.read_text(encoding="utf-8")
            self.assertNotIn('"answer"', src, msg=f"Forbidden interaction approval token in {script.name}")
            self.assertNotIn("'answer'", src, msg=f"Forbidden interaction approval token in {script.name}")
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertIn(alias.name.split(".")[0], stdlib_names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertIn(node.module.split(".")[0], stdlib_names)

        # Cross-script canonical family & alias regex consistency: handoff_lib == trigger_review == manage_reviewers
        hl_mod = self.load_module(CORE_ASSETS_DIR / "handoff_lib.py", "handoff_lib_check_mod")
        tr_mod = self.load_module(TRIGGER_SCRIPT, "trigger_review_check_mod")
        mr_mod = self.load_module(MANAGE_REVIEWERS_SCRIPT, "manage_reviewers_check_mod")
        self.assertEqual(tuple(hl_mod.CANONICAL_FAMILIES), tuple(tr_mod.CANONICAL_FAMILIES))
        self.assertEqual(tuple(tr_mod.CANONICAL_FAMILIES), tuple(mr_mod.CANONICAL_FAMILIES))
        hl_pats = [(k, p.pattern, p.flags) for k, p in hl_mod._FAMILY_ALIAS_PATTERNS]
        tr_pats = [(k, p.pattern, p.flags) for k, p in tr_mod.FAMILY_ALIAS_PATTERNS]
        mr_pats = [(k, p.pattern, p.flags) for k, p in mr_mod.FAMILY_ALIAS_PATTERNS]
        self.assertEqual(len(hl_pats), 14)
        self.assertEqual(hl_pats, tr_pats, msg="FAMILY_ALIAS_PATTERNS drift between handoff_lib and trigger_review")
        self.assertEqual(tr_pats, mr_pats, msg="FAMILY_ALIAS_PATTERNS drift between trigger_review and manage_reviewers")

        # Verify conditional activation doc explicitly requires Mirasim host detection and local state security notice
        doc_text = MIRASIM_DOC.read_text(encoding="utf-8")
        self.assertIn("宿主条件激活门控", doc_text)
        self.assertIn("非 Mirasim", doc_text)
        self.assertIn("本地状态目录安全提示", doc_text)
        self.assertIn("hmac.key", doc_text)

    def _dispatch_initial_committed(self, ws: Path, card_id: str, extra_dry: list[str] | None = None) -> dict:
        p_dry = self._dry_run(ws, card_id, ["--mode", "mcp-lock", *(extra_dry or [])])
        self.assertEqual(p_dry.returncode, 0, msg=p_dry.stdout + p_dry.stderr)
        d = json.loads(p_dry.stdout)
        p_cf = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", card_id,
                "--confirm-nonce", d["nonce"],
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_cf.returncode, 0, msg=p_cf.stdout + p_cf.stderr)
        c = json.loads(p_cf.stdout)
        p_cm = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--commit", "--fp", c["fp"], "--session-key", f"antigravity:{card_id}-r1",
                "--state-dir", str(self.state_dir),
            ],
        )
        self.assertEqual(p_cm.returncode, 0, msg=p_cm.stdout + p_cm.stderr)
        return c

    def test_r2_p0_initial_parent_fp_forbidden_and_rework_chain_isolation(self) -> None:
        ws = self.make_workspace(card_id="TRD5", card_text=make_card_text(card_id="TRD5", status="⬜可派"))
        (ws / "文档" / "任务卡" / "TRD7_测试卡.md").write_text(
            make_card_text(card_id="TRD7", status="⬜可派"), encoding="utf-8", newline="\n"
        )
        t5 = self._dispatch_initial_committed(ws, "TRD5", ["--max-rework-rounds", "2"])
        t7 = self._dispatch_initial_committed(ws, "TRD7")

        # 1. Initial dispatch with --parent-fp rejected across --dry-run, --confirm-nonce, and direct path
        for pfp_val in (t5["fp"], ""):
            p_dry_bad = self._dry_run(ws, "TRD7", ["--parent-fp", pfp_val])
            self.assertEqual(p_dry_bad.returncode, 1)
            out_b = json.loads(p_dry_bad.stdout)
            self.assertFalse(out_b["ok"])
            self.assertEqual(out_b["action"], "REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL")

        # Create clean initial contract for TRD7, then try --confirm-nonce with CLI --parent-fp & forged signed parent_fp
        p_clean = self._dry_run(ws, "TRD7", ["--mode", "mcp-lock"])
        self.assertEqual(p_clean.returncode, 0, msg=p_clean.stderr)
        clean_nonce = json.loads(p_clean.stdout)["nonce"]

        p_cf_cli = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRD7",
                "--confirm-nonce", clean_nonce, "--parent-fp", t5["fp"],
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_cf_cli.returncode, 1)
        self.assertEqual(json.loads(p_cf_cli.stdout)["action"], "REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL")

        mod = self.load_module(DISPATCH_SCRIPT, "dispatch_executor_r2_p0_mod")
        conf_path = self.state_dir / "dispatch-confirmations" / f"{clean_nonce}.json"
        contract = json.loads(conf_path.read_text(encoding="utf-8"))
        contract["parent_fp"] = t5["fp"]
        hkey = mod.load_hmac_key_readonly(self.state_dir / "hmac.key")
        c_sha, c_hmac = mod.compute_contract_integrity(contract, hkey)
        contract["contract_sha256"] = c_sha
        contract["contract_hmac"] = c_hmac
        conf_path.write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")

        p_cf_forged = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRD7",
                "--confirm-nonce", clean_nonce,
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_cf_forged.returncode, 1)
        self.assertEqual(json.loads(p_cf_forged.stdout)["action"], "REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL")
        self.assertFalse(json.loads(conf_path.read_text(encoding="utf-8"))["used"])

        # Direct path _execute_dispatch_locked with rework=False & parent_fp rejected
        import argparse
        dummy_args = argparse.Namespace(
            mirasim_cmd=str(self.mock_cli), port=4970, allow_dirty_worktree=False,
            hold_ttl=600, quiet="default", timeout=15000,
        )
        rc_direct = mod._execute_dispatch_locked(
            dummy_args,
            mod.get_paths(str(self.state_dir), None),
            ws=ws,
            card_path=ws / "文档" / "任务卡" / "TRD7_测试卡.md",
            card_id="TRD7",
            exec_prompt_sha=contract["exec_prompt_sha"],
            agent="antigravity",
            model="gemini-4-neon",
            effort="high",
            route=None,
            assistant=None,
            worktree=False,
            branch=None,
            swarm=False,
            swarm_models=None,
            round_num=1,
            fp=contract["fp"],
            card_key=contract["card_key"],
            effective_mode="mcp-lock",
            nonce=None,
            rework=False,
            parent_fp=t5["fp"],
            root_fp=t5["fp"],
        )
        self.assertEqual(rc_direct, 1)

        # 2. Move TRD5 & TRD7 to 🔵待收口; test cross-card, cross-ws, broken, cyclic, poisoned chains
        (ws / "文档" / "任务卡" / "TRD5_测试卡.md").write_text(
            make_card_text(card_id="TRD5", status="🔵待收口"), encoding="utf-8", newline="\n"
        )
        (ws / "文档" / "任务卡" / "TRD7_测试卡.md").write_text(
            make_card_text(card_id="TRD7", status="🔵待收口"), encoding="utf-8", newline="\n"
        )

        # Cross-card at --dry-run --rework, --auto-rework, --grant-rework, and forged --confirm-nonce
        p_cc_dry = self._dry_run(ws, "TRD7", ["--rework", "--parent-fp", t5["fp"]])
        self.assertEqual(p_cc_dry.returncode, 1)
        self.assertEqual(json.loads(p_cc_dry.stdout)["action"], "REWORK_CARD_MISMATCH")

        p_cc_ar = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRD7", "--auto-rework",
                "--parent-fp", t5["fp"], "--rework-note", "borrow TRD5",
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_cc_ar.returncode, 1)
        self.assertEqual(json.loads(p_cc_ar.stdout)["action"], "REWORK_CARD_MISMATCH")

        p_cc_gr = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--grant-rework", "--fp", t5["fp"], "--card", "TRD7",
                "--max-rework-rounds", "5", "--reason", "wrong card",
                "--state-dir", str(self.state_dir),
            ],
        )
        self.assertEqual(p_cc_gr.returncode, 1)
        self.assertEqual(json.loads(p_cc_gr.stdout)["action"], "REWORK_CARD_MISMATCH")

        # Forged signed rework contract with cross-card parent_fp rejected at --confirm-nonce
        p_legit_rw_dry = self._dry_run(ws, "TRD7", ["--rework", "--parent-fp", t7["fp"], "--mode", "mcp-lock"])
        self.assertEqual(p_legit_rw_dry.returncode, 0, msg=p_legit_rw_dry.stderr)
        rw_nonce = json.loads(p_legit_rw_dry.stdout)["nonce"]
        rw_conf_p = self.state_dir / "dispatch-confirmations" / f"{rw_nonce}.json"
        rw_c = json.loads(rw_conf_p.read_text(encoding="utf-8"))
        rw_c["parent_fp"] = t5["fp"]
        r_sha, r_hmac = mod.compute_contract_integrity(rw_c, hkey)
        rw_c["contract_sha256"] = r_sha
        rw_c["contract_hmac"] = r_hmac
        rw_conf_p.write_text(json.dumps(rw_c, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        p_cc_cf = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRD7", "--confirm-nonce", rw_nonce,
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_cc_cf.returncode, 1)
        self.assertEqual(json.loads(p_cc_cf.stdout)["action"], "REWORK_CARD_MISMATCH")

        # Cross-workspace borrowing (same card_id TRD5 in ws2) rejected
        ws2 = self.tmp / "ws_other_rework"
        (ws2 / "文档" / "任务卡").mkdir(parents=True, exist_ok=True)
        (ws2 / "文档" / "任务卡" / "TRD5_测试卡.md").write_text(
            make_card_text(card_id="TRD5", status="🔵待收口"), encoding="utf-8", newline="\n"
        )
        p_ws2 = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws2), "--card", "TRD5", "--auto-rework",
                "--parent-fp", t5["fp"], "--rework-note", "cross ws",
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_ws2.returncode, 1)
        self.assertEqual(json.loads(p_ws2.stdout)["action"], "REWORK_CHAIN_WORKSPACE_MISMATCH")

        # Tampered ledger cases: poisoned initial, poisoned child, root mismatch, cached child auth, broken, cyclic
        ledger_path = self.state_dir / "executor-dispatcher-state.json"
        orig_ledger = json.loads(ledger_path.read_text(encoding="utf-8"))

        def run_with_ledger(mut_fn, parent_fp_arg: str, expected_action: str) -> None:
            led = json.loads(json.dumps(orig_ledger))
            mut_fn(led)
            ledger_path.write_text(json.dumps(led, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
            p_t = self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TRD7", "--auto-rework",
                    "--parent-fp", parent_fp_arg, "--rework-note", "adversarial",
                    "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
                ],
            )
            self.assertEqual(p_t.returncode, 1, msg=f"Expected rc=1 for {expected_action}, got {p_t.stdout}")
            self.assertEqual(json.loads(p_t.stdout)["action"], expected_action)

        run_with_ledger(
            lambda l: l["records"][t7["fp"]].update({"parent_fp": t5["fp"], "root_fp": t5["fp"]}),
            t7["fp"],
            "REWORK_PARENT_FP_FORBIDDEN_ON_INITIAL",
        )

        def _mk_cross_child(l):
            c = dict(l["records"][t7["fp"]])
            c.update({"fp": "trd7_cross_child", "round": 2, "rework": True, "parent_fp": t5["fp"], "root_fp": t5["fp"]})
            l["records"]["trd7_cross_child"] = c

        run_with_ledger(_mk_cross_child, "trd7_cross_child", "REWORK_CARD_MISMATCH")

        run_with_ledger(
            lambda l: l["records"][t7["fp"]].update({"root_fp": t5["fp"]}),
            t7["fp"],
            "REWORK_ROOT_MISMATCH",
        )

        def _mk_fake_auth(l):
            c = dict(l["records"][t7["fp"]])
            c.update({"fp": "trd7_fake_auth", "round": 2, "rework": True, "parent_fp": t7["fp"], "root_fp": t7["fp"], "max_rework_rounds": 99})
            l["records"]["trd7_fake_auth"] = c

        run_with_ledger(_mk_fake_auth, "trd7_fake_auth", "REWORK_UNAUTHORIZED")

        def _mk_broken(l):
            c = dict(l["records"][t7["fp"]])
            c.update({"fp": "trd7_broken", "round": 2, "rework": True, "parent_fp": "missing_fp", "root_fp": "missing_fp"})
            l["records"]["trd7_broken"] = c

        run_with_ledger(_mk_broken, "trd7_broken", "REWORK_CHAIN_BROKEN")

        def _mk_cycle(l):
            ca = dict(l["records"][t7["fp"]])
            ca.update({"fp": "trd7_cyc_a", "round": 2, "rework": True, "parent_fp": "trd7_cyc_b", "root_fp": "trd7_cyc_a"})
            cb = dict(l["records"][t7["fp"]])
            cb.update({"fp": "trd7_cyc_b", "round": 3, "rework": True, "parent_fp": "trd7_cyc_a", "root_fp": "trd7_cyc_a"})
            l["records"]["trd7_cyc_a"] = ca
            l["records"]["trd7_cyc_b"] = cb

        run_with_ledger(_mk_cycle, "trd7_cyc_a", "REWORK_CHAIN_CYCLE")

        # 3. Restore clean ledger; same-card same-ws multi-round chain up to cap=2 succeeds, then cap & root reset blocked
        ledger_path.write_text(json.dumps(orig_ledger, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        p_r2 = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRD5", "--auto-rework",
                "--parent-fp", t5["fp"], "--rework-note", "legit r2", "--mode", "mcp-lock",
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_r2.returncode, 0, msg=p_r2.stdout + p_r2.stderr)
        r2 = json.loads(p_r2.stdout)
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--commit", "--fp", r2["fp"], "--session-key", "antigravity:TRD5-r2", "--state-dir", str(self.state_dir)],
        ).returncode, 0)

        p_r3 = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TRD5", "--auto-rework",
                "--parent-fp", r2["fp"], "--rework-note", "legit r3", "--mode", "mcp-lock",
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_r3.returncode, 0, msg=p_r3.stdout + p_r3.stderr)
        r3 = json.loads(p_r3.stdout)
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--commit", "--fp", r3["fp"], "--session-key", "antigravity:TRD5-r3", "--state-dir", str(self.state_dir)],
        ).returncode, 0)

        # Both passing latest r3["fp"] and attempting cap reset via root t5["fp"] MUST be blocked
        for pfp_over in (r3["fp"], t5["fp"]):
            p_over = self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TRD5", "--auto-rework",
                    "--parent-fp", pfp_over, "--rework-note", "over cap", "--mode", "mcp-lock",
                    "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
                ],
            )
            self.assertEqual(p_over.returncode, 1)
            self.assertEqual(json.loads(p_over.stdout)["action"], "REWORK_ROUND_LIMIT_EXCEEDED")

    def test_r2_p1_state_gate_fenced_html_comment_and_unique_progress_section(self) -> None:
        def build_card(
            status: str = "⬜可派",
            *,
            heading: str = "## 进度回写",
            status_line: str | None = None,
            prefix: str = "",
            extra_in_progress: str = "",
        ) -> str:
            st = status_line if status_line is not None else f"- 状态：{status}"
            parts = ["# 任务卡 TRD9：状态门控测试", "", "> 产物类型：工程代码", ""]
            if prefix:
                parts.extend([prefix, ""])
            parts.extend([heading, "", st, "- 执行方：未开始", "- 复核方：未开始"])
            if extra_in_progress:
                parts.append(extra_in_progress)
            parts.extend(["", "## 📋 执行方派发提示词", "", "```text", "请执行 TRD9。", "```", ""])
            return "\n".join(parts)

        ws = self.make_workspace(card_id="TRD9", card_text=build_card("⬜可派"))
        t9 = self._dispatch_initial_committed(ws, "TRD9", ["--max-rework-rounds", "3"])
        card_p = ws / "文档" / "任务卡" / "TRD9_测试卡.md"

        def try_auto(note: str) -> subprocess.CompletedProcess:
            return self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TRD9", "--auto-rework",
                    "--parent-fp", t9["fp"], "--rework-note", note,
                    "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
                ],
            )

        # 1. Backtick fence, tilde fence, HTML comment, outside-section, indented spoofs -> REWORK_STATUS_BLOCKED
        spoof_cards = [
            build_card("✅已收口", prefix="## 示例\n\n```markdown\n## 进度回写\n- 状态：🔵待收口\n```"),
            build_card("✅已收口", prefix="## 示例\n\n~~~markdown\n- 状态：🔵待收口\n~~~"),
            build_card("✅已收口", prefix="<!-- - 状态：🔵待收口 -->"),
            build_card("✅已收口", prefix="<!--\n## 进度回写\n- 状态：🔵待收口\n-->"),
            build_card("✅已收口", prefix="## 背景\n\n- 状态：🔵待收口"),
            build_card("✅已收口", extra_in_progress="- 历史：\n  - 状态：🔵待收口"),
            build_card(status_line="  - 状态：🔵待收口"),
        ]
        for idx, txt in enumerate(spoof_cards):
            card_p.write_text(txt, encoding="utf-8", newline="\n")
            p_sp = try_auto(f"spoof-{idx}")
            self.assertEqual(p_sp.returncode, 1, msg=f"Spoof #{idx} should fail")
            self.assertEqual(json.loads(p_sp.stdout)["action"], "REWORK_STATUS_BLOCKED", msg=f"Spoof #{idx}: {p_sp.stdout}")

        # 2. Structural ambiguity: duplicate visible sections, missing section, duplicate top-level status, cross-line status
        structural_bad = [
            (build_card("🔵待收口", prefix="## 进度回写（旧）\n\n- 状态：✅已收口"), "二义性"),
            (build_card("🔵待收口", heading="## 其他章节"), "缺少可见"),
            (build_card("🔵待收口", extra_in_progress="* 状态：✅已收口"), "多行顶格状态"),
            (build_card(status_line="- 状态：\n🔵待收口"), "为空"),
        ]
        for txt, expected_err in structural_bad:
            card_p.write_text(txt, encoding="utf-8", newline="\n")
            p_sb = try_auto("structural")
            self.assertEqual(p_sb.returncode, 1)
            self.assertIn(expected_err, p_sb.stderr)

        # 3. Valid heading & status variants pass --dry-run --rework
        valid_combos = [
            ("##进度回写", "- 状态：🔵待收口", "```html\n<!-- unclosed inside fence\n```"),
            ("### 进度回写（R2）", "* 状态：🟡待复核", "<!--\n## 进度回写\n- 状态：✅已收口\n-->"),
            ("## 进度回写：最新", "状态：⛔退回", ""),
            ("## 进度回写", "- **状态**：⬜可派", ""),
        ]
        for heading, st_line, pref in valid_combos:
            card_p.write_text(build_card(heading=heading, status_line=st_line, prefix=pref), encoding="utf-8", newline="\n")
            p_ok = self._dry_run(ws, "TRD9", ["--rework", "--parent-fp", t9["fp"]])
            self.assertEqual(p_ok.returncode, 0, msg=f"Valid combo {(heading, st_line)!r} failed: {p_ok.stdout}\n{p_ok.stderr}")


class TestManageReviewers(MirasimToolsTestBase):
    def test_discover_models_catalog_grouping_and_offline_cli_graceful(self) -> None:
        cat_path = self.tmp / "magpie-catalog.json"
        cat_path.write_text(json.dumps({
            "at": "2026-12-27T08:00:00Z",
            "models": [
                {"id": "gw-a/minimax-m4", "provider": "gw-a", "displayName": "MiniMax-M4", "reasoningLevels": ["high", "max"]},
                {"id": "direct/minimax-m4", "provider": "direct-cn", "displayName": "MiniMax-M4", "reasoningLevels": ["high"]},
                {"id": "gw-b/glm-5-3", "provider": "gw-b", "displayName": "GLM-5.3", "reasoningLevels": ["high"]},
            ],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        # 1. Online CLI + multi-provider catalog
        p_on = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--discover-models",
                "--catalog-path", str(cat_path),
                "--mirasim-bin", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_on.returncode, 0, msg=p_on.stderr)
        d_on = json.loads(p_on.stdout)
        self.assertTrue(d_on["ok"])
        self.assertTrue(d_on["catalog"]["available"])
        self.assertEqual(d_on["catalog"]["grouped_count"], 2)
        by_name = {g["displayName"]: g for g in d_on["catalog"]["grouped_models"]}
        self.assertTrue(by_name["MiniMax-M4"]["multi_source"])
        self.assertEqual(by_name["MiniMax-M4"]["providers"], ["direct-cn", "gw-a"])
        self.assertFalse(by_name["GLM-5.3"]["multi_source"])
        self.assertTrue(d_on["cli"]["available"])
        self.assertIsNotNone(d_on["cli"]["chat_assistants"])

        # 2. Offline CLI graceful fallback (still ok=True with catalog results + warnings)
        self.set_behavior({"agents_fail": True, "assistants_fail": True})
        p_off = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--discover-models",
                "--catalog-path", str(cat_path),
                "--mirasim-bin", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_off.returncode, 0, msg=p_off.stderr)
        d_off = json.loads(p_off.stdout)
        self.assertTrue(d_off["ok"])
        self.assertTrue(d_off["catalog"]["available"])
        self.assertFalse(d_off["cli"]["available"])
        self.assertTrue(len(d_off["warnings"]) >= 1)

    def test_add_family_reviewer_fallback_validation_and_sync_handoff_config(self) -> None:
        cfg_file = self.tmp / "managed-reviewers.json"
        shutil.copy2(EXAMPLE_CONFIG, cfg_file)

        # 1. --list-reviewers
        p_ls = self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(cfg_file), "--list-reviewers"])
        self.assertEqual(p_ls.returncode, 0, msg=p_ls.stderr)
        ls_data = json.loads(p_ls.stdout)
        self.assertEqual(ls_data["version"], 2)
        self.assertEqual(ls_data["reviewers_count"], 3)

        # 2. --add-family accepts valid custom family & rejects illegal names/aliases/collisions
        p_af = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--add-family", "QuantumLab", "--aliases", "quantumlab,ql-model"],
        )
        self.assertEqual(p_af.returncode, 0, msg=p_af.stderr)
        self.assertEqual(json.loads(p_af.stdout)["action"], "ADD_FAMILY")

        for bad_name, bad_aliases in (
            ("", "a1"),
            ("Bad Space", "a1"),
            ("UNKNOWN", "a1"),
            ("Foo+Bar", "a1"),
            ("Foo[Bar]", "a1"),
            ("Google", "g-alias"),
            ("ValidName", "UNKNOWN"),
            ("ValidName", "gemini"),
        ):
            p_bad = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                ["--config", str(cfg_file), "--add-family", bad_name, "--aliases", bad_aliases],
            )
            self.assertNotEqual(p_bad.returncode, 0, msg=f"Invalid family ({bad_name!r}, {bad_aliases!r}) must be rejected")

        # 3. --add-reviewer accepts built-in + custom family, rejects unregistered/UNKNOWN, guards duplicates
        p_ar_builtin = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_file), "--add-reviewer", "reviewer-minimax",
                "--name", "MiniMaxReviewer", "--family", "MiniMax",
                "--agent", "pi", "--model", "gw-a/minimax-m4", "--effort", "max", "--source", "gw-a",
            ],
        )
        self.assertEqual(p_ar_builtin.returncode, 0, msg=p_ar_builtin.stderr)

        p_ar_custom = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_file), "--add-reviewer", "reviewer-quantum",
                "--name", "QuantumReviewer", "--family", "QuantumLab",
                "--agent", "pi", "--model", "ql-model-70b", "--source", "local-cluster",
            ],
        )
        self.assertEqual(p_ar_custom.returncode, 0, msg=p_ar_custom.stderr)

        # Unregistered & UNKNOWN families rejected
        for bad_fam in ("UnregisteredLab", "UNKNOWN"):
            p_ar_bad = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_file), "--add-reviewer", "reviewer-bad",
                    "--name", "Bad", "--family", bad_fam,
                    "--agent", "pi", "--model", "m",
                ],
            )
            self.assertNotEqual(p_ar_bad.returncode, 0)

        # Duplicate reviewer blocked without --update, allowed with --update
        p_dup = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_file), "--add-reviewer", "reviewer-quantum",
                "--name", "QuantumReviewer2", "--family", "QuantumLab",
                "--agent", "pi", "--model", "ql-model-90b",
            ],
        )
        self.assertNotEqual(p_dup.returncode, 0)
        p_upd = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_file), "--add-reviewer", "reviewer-quantum",
                "--name", "QuantumReviewer2", "--family", "QuantumLab",
                "--agent", "pi", "--model", "ql-model-90b", "--update",
            ],
        )
        self.assertEqual(p_upd.returncode, 0, msg=p_upd.stderr)

        # 4. --add-fallback append + duplicate rejection + --update
        p_fb1 = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_file), "--add-fallback", "reviewer-minimax",
                "--source", "direct-cn", "--agent", "pi", "--model", "direct/minimax-m4", "--effort", "high",
            ],
        )
        self.assertEqual(p_fb1.returncode, 0, msg=p_fb1.stderr)
        p_fb_dup = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_file), "--add-fallback", "reviewer-minimax",
                "--source", "direct-cn", "--agent", "pi", "--model", "direct/minimax-m4-v2",
            ],
        )
        self.assertNotEqual(p_fb_dup.returncode, 0)
        p_fb_upd = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_file), "--add-fallback", "reviewer-minimax",
                "--source", "direct-cn", "--agent", "pi", "--model", "direct/minimax-m4-v2", "--update",
            ],
        )
        self.assertEqual(p_fb_upd.returncode, 0, msg=p_fb_upd.stderr)

        # 5. --sync-handoff-config preserves existing keys & cross-verifies cleanly with core handoff_lib.py
        ws_sync = self.make_workspace(card_id="TSYNC")
        hc_path = ws_sync / "handoff_config.json"
        hc_path.write_text(json.dumps({
            "board_recent_closed": 12,
            "a002_ignore_globs": ["legacy/*.py"],
            "custom_families": {"ExistingLab": ["existinglab"]},
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        p_sync = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--sync-handoff-config", str(ws_sync)],
        )
        self.assertEqual(p_sync.returncode, 0, msg=p_sync.stderr)
        sync_out = json.loads(p_sync.stdout)
        self.assertIn("QuantumLab", sync_out["added_families"])
        self.assertIn("LocalLab", sync_out["added_families"])
        self.assertIn("board_recent_closed", sync_out["preserved_keys"])

        synced_hc = json.loads(hc_path.read_text(encoding="utf-8"))
        self.assertEqual(synced_hc["board_recent_closed"], 12)
        self.assertEqual(synced_hc["a002_ignore_globs"], ["legacy/*.py"])
        self.assertIn("ExistingLab", synced_hc["custom_families"])
        self.assertIn("QuantumLab", synced_hc["custom_families"])

        # Cross-verify synced handoff_config.json directly with core assets/handoff_lib.py!
        hl_mod = self.load_module(CORE_ASSETS_DIR / "handoff_lib.py", "handoff_lib_sync_verify")
        hc_obj = hl_mod.load_handoff_config(ws_sync)
        self.assertEqual(hc_obj.warnings, (), msg=f"Unexpected handoff_lib warnings: {hc_obj.warnings}")
        self.assertIn("QuantumLab", hc_obj.custom_families)
        self.assertEqual(hl_mod.normalize_family_name("ql-model-90b", custom_families=hc_obj.custom_families), "QuantumLab")

        # 6. Regression: `zcode` is NOT a built-in GLM alias; custom family {"MyZLab": ["zcode"]} accepted by both manage_reviewers & trigger_review
        p_zlab = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--add-family", "MyZLab", "--aliases", "zcode"],
        )
        self.assertEqual(p_zlab.returncode, 0, msg=p_zlab.stderr)
        ws_zlab = self.make_workspace(
            card_id="TZLAB",
            card_text=make_card_text(
                card_id="TZLAB",
                exec_line="已完成（工具：CLI｜模型：zcode-1｜家族：【MyZLab】｜日期：2026-12-27）",
            ),
        )
        p_tr_zlab = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_zlab), "--card", "TZLAB",
                "--config", str(cfg_file),
                "--state-path", str(self.state_dir / "zlab_state.json"),
                "--dry-run",
            ],
        )
        self.assertEqual(p_tr_zlab.returncode, 0, msg=f"trigger_review rejected valid MyZLab/zcode config: {p_tr_zlab.stderr}")
        self.assertEqual(json.loads(p_tr_zlab.stdout)["effective_exec_families"], ["MyZLab"])

    def test_r2_p1_nfkc_fallback_validation_remove_cli_update_preserve_empty_and_sync_guard(self) -> None:
        cfg_file = self.tmp / "r2_managed.json"
        cfg_file.write_text(json.dumps({
            "version": 2,
            "default_port": 4970,
            "default_room": "general",
            "default_order": {
                "code_and_analysis": ["reviewer-code", "rev-q"],
                "prose_and_report": ["reviewer-code", "rev-q"],
            },
            "custom_families": {"EmptyFam": [], "GoodFam": ["gf"], "QuantumLab": ["ql-model"]},
            "assistants": {
                "reviewer-code": {
                    "id": "reviewer-code", "uid": "custom-code-uid", "name": "CodeRev1", "family": "Cognition",
                    "source": "primary-gw",
                    "aliases": ["reviewer-code", "cog-main"],
                    "notes": "preserve-this-note",
                    "prompt_fallback": {
                        "source": "primary-gw", "agent": "pi", "model": "devin/swe-2.1",
                        "effort": "max", "route": "own", "assistant": "assist-x", "use_assistant": True,
                    },
                    "fallbacks": [
                        {"source": "fb-one", "agent": "pi", "model": "backup/swe-2.1", "family": "Cognition", "effort": "high"},
                        {"source": "fb-two", "agent": "pi", "model": "lab/swe-2.2", "family": "Cognition", "effort": "medium"},
                    ],
                },
                "rev-q": {
                    "id": "rev-q", "uid": "ai-rev-q", "name": "QRev", "family": "QuantumLab",
                    "prompt_fallback": {"agent": "pi", "model": "ql-model-70b", "effort": "high"},
                    "fallbacks": [],
                },
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")

        # 1. NFKC normalization rejects fullwidth UNKNOWN / UNK / Google / Foo+Bar across add-family/add-reviewer/add-fallback
        for bad_fam in ("\uff35\uff2e\uff2b\uff2e\uff2f\uff37\uff2e", "\uff35\uff2e\uff2b", "\uff27\uff4f\uff4f\uff47\uff4c\uff45", "\uff26\uff4f\uff4f\uff0b\uff22\uff41\uff52"):
            self.assertNotEqual(
                self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(cfg_file), "--add-family", bad_fam, "--aliases", "a1"]).returncode,
                0,
                msg=f"Fullwidth family {bad_fam!r} must be rejected",
            )
        self.assertNotEqual(
            self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(cfg_file), "--add-family", "ValidFam", "--aliases", "\uff35\uff2e\uff2b\uff2e\uff2f\uff37\uff2e"]).returncode,
            0,
        )
        for extra_ar in (
            ["--family", "\uff35\uff2e\uff2b\uff2e\uff2f\uff37\uff2e", "--model", "deepseek-r1"],
            ["--family", "DeepSeek", "--model", "UNKNOWN"],
            ["--family", "DeepSeek", "--model", "\uff35\uff2e\uff2b\uff2e\uff2f\uff37\uff2e"],
            ["--family", "DeepSeek", "--model", "deepseek-gateway/gemini-4"],
            ["--family", "DeepSeek", "--model", "gemini-4"],
            ["--family", "DeepSeek", "--model", "deepseek-r1", "--source", "\uff35\uff2e\uff2b\uff2e\uff2f\uff37\uff2e"],
        ):
            self.assertNotEqual(
                self.run_script(
                    MANAGE_REVIEWERS_SCRIPT,
                    ["--config", str(cfg_file), "--add-reviewer", "rev-bad", "--name", "Bad", "--agent", "pi", *extra_ar],
                ).returncode,
                0,
            )

        # 2. --add-fallback strong validation & explicit matching --family support
        for extra_fb in (
            ["--source", "UNKNOWN", "--model", "backup/swe-2.1"],
            ["--source", "labx", "--model", "UNKNOWN"],
            ["--source", "labx", "--model", "\uff35\uff2e\uff2b\uff2e\uff2f\uff37\uff2e"],
            ["--source", "labx", "--model", "deepseek-gateway/gemini-4"],
            ["--source", "labx", "--model", "gemini-4"],
            ["--source", "labx", "--model", "internal-router-7"],
            ["--source", "labx", "--model", "internal-router-7", "--family", "Google"],
            ["--source", "labx", "--model", "internal-router-7", "--family", "\uff35\uff2e\uff2b\uff2e\uff2f\uff37\uff2e"],
        ):
            self.assertNotEqual(
                self.run_script(
                    MANAGE_REVIEWERS_SCRIPT,
                    ["--config", str(cfg_file), "--add-fallback", "reviewer-code", "--agent", "pi", *extra_fb],
                ).returncode,
                0,
            )

        p_fb_ok = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_file), "--add-fallback", "reviewer-code",
                "--source", "corp-router", "--agent", "pi", "--model", "internal-router-7", "--family", "Cognition",
            ],
        )
        self.assertEqual(p_fb_ok.returncode, 0, msg=p_fb_ok.stderr)
        self.assertEqual(json.loads(p_fb_ok.stdout)["fallback"]["family"], "Cognition")

        # 3. Writing config preserves pre-existing EmptyFam: [] verbatim & trigger_review tolerates it
        p_af = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--add-family", "NewFam", "--aliases", "nf-model"],
        )
        self.assertEqual(p_af.returncode, 0, msg=p_af.stderr)
        self.assertEqual(json.loads(cfg_file.read_text(encoding="utf-8"))["custom_families"].get("EmptyFam"), [])
        ws_ok = self.make_workspace(card_id="TR2M1")
        p_tr_emp = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_ok), "--card", "TR2M1",
                "--config", str(cfg_file), "--state-path", str(self.state_dir / "st_emp.json"), "--dry-run",
            ],
        )
        self.assertEqual(p_tr_emp.returncode, 0, msg=p_tr_emp.stderr)

        # 4. --add-reviewer --update preserves omitted fields; --no-use-assistant clears use_assistant
        p_upd = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_file), "--add-reviewer", "reviewer-code",
                "--name", "CodeRev2", "--agent", "pi2", "--model", "devin/swe-2.3", "--family", "Cognition", "--update",
            ],
        )
        self.assertEqual(p_upd.returncode, 0, msg=p_upd.stderr)
        rc_after = json.loads(cfg_file.read_text(encoding="utf-8"))["assistants"]["reviewer-code"]
        self.assertEqual(rc_after["uid"], "custom-code-uid")
        self.assertEqual(rc_after["source"], "primary-gw")
        self.assertEqual(rc_after["notes"], "preserve-this-note")
        self.assertIn("cog-main", rc_after["aliases"])
        self.assertEqual(len(rc_after["fallbacks"]), 3)
        pf_after = rc_after["prompt_fallback"]
        self.assertEqual(pf_after["effort"], "max")
        self.assertEqual(pf_after["route"], "own")
        self.assertEqual(pf_after["assistant"], "assist-x")
        self.assertTrue(pf_after["use_assistant"])

        p_no_asst = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_file), "--add-reviewer", "reviewer-code",
                "--name", "CodeRev2", "--agent", "pi2", "--model", "devin/swe-2.3", "--family", "Cognition",
                "--no-use-assistant", "--update",
            ],
        )
        self.assertEqual(p_no_asst.returncode, 0, msg=p_no_asst.stderr)
        self.assertFalse(json.loads(cfg_file.read_text(encoding="utf-8"))["assistants"]["reviewer-code"]["prompt_fallback"]["use_assistant"])

        # 5. --remove-family, --remove-reviewer, --remove-fallback (by name & 0-based index, plus --dry-run)
        self.assertNotEqual(
            self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(cfg_file), "--remove-family", "QuantumLab"]).returncode,
            0,
            msg="Referenced custom family must not be removed",
        )
        p_rfb_dry = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--remove-fallback", "reviewer-code", "--source", "FB-ONE", "--dry-run"],
        )
        self.assertEqual(p_rfb_dry.returncode, 0, msg=p_rfb_dry.stderr)
        self.assertEqual(len(json.loads(cfg_file.read_text(encoding="utf-8"))["assistants"]["reviewer-code"]["fallbacks"]), 3)

        p_rfb_name = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--remove-fallback", "reviewer-code", "--source", "FB-ONE"],
        )
        self.assertEqual(p_rfb_name.returncode, 0, msg=p_rfb_name.stderr)
        self.assertEqual(len(json.loads(cfg_file.read_text(encoding="utf-8"))["assistants"]["reviewer-code"]["fallbacks"]), 2)

        p_rfb_idx = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--remove-fallback", "reviewer-code", "--source", "0"],
        )
        self.assertEqual(p_rfb_idx.returncode, 0, msg=p_rfb_idx.stderr)
        self.assertEqual(len(json.loads(cfg_file.read_text(encoding="utf-8"))["assistants"]["reviewer-code"]["fallbacks"]), 1)

        self.assertNotEqual(
            self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(cfg_file), "--remove-fallback", "reviewer-code", "--source", "9"]).returncode,
            0,
        )

        p_rr = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--remove-reviewer", "rev-q"],
        )
        self.assertEqual(p_rr.returncode, 0, msg=p_rr.stderr)
        disk_rr = json.loads(cfg_file.read_text(encoding="utf-8"))
        self.assertNotIn("rev-q", disk_rr["assistants"])
        self.assertNotIn("rev-q", disk_rr["default_order"]["code_and_analysis"])
        self.assertNotIn("rev-q", disk_rr["default_order"]["prose_and_report"])

        # Now QuantumLab is unused: --dry-run succeeds without deleting, then real remove deletes while preserving EmptyFam
        p_rf_dry = self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(cfg_file), "--remove-family", "QuantumLab", "--dry-run"])
        self.assertEqual(p_rf_dry.returncode, 0, msg=p_rf_dry.stderr)
        self.assertIn("QuantumLab", json.loads(cfg_file.read_text(encoding="utf-8"))["custom_families"])

        p_rf_ok = self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(cfg_file), "--remove-family", "QuantumLab"])
        self.assertEqual(p_rf_ok.returncode, 0, msg=p_rf_ok.stderr)
        disk_rf = json.loads(cfg_file.read_text(encoding="utf-8"))
        self.assertNotIn("QuantumLab", disk_rf["custom_families"])
        self.assertEqual(disk_rf["custom_families"].get("EmptyFam"), [])

        # Built-in / missing removals rejected
        self.assertNotEqual(self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(cfg_file), "--remove-family", "Google"]).returncode, 0)
        self.assertNotEqual(self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(cfg_file), "--remove-family", "MissingFam"]).returncode, 0)
        self.assertNotEqual(self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(cfg_file), "--remove-reviewer", "missing-rev"]).returncode, 0)

        # 6. --sync-handoff-config rejects skill-repo targets & verifies readback on valid workspace
        fake_skill = self.tmp / "fake_skill_repo"
        (fake_skill / "assets").mkdir(parents=True)
        (fake_skill / "assets" / "handoff_lib.py").write_text("# mock\n", encoding="utf-8", newline="\n")
        for target_repo in (PACK_ROOT, fake_skill):
            p_forb = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                ["--config", str(cfg_file), "--sync-handoff-config", str(target_repo)],
            )
            self.assertNotEqual(p_forb.returncode, 0)
            self.assertIn("SKILL_REPO_TARGET_FORBIDDEN", p_forb.stderr)
        self.assertFalse((PACK_ROOT / "handoff_config.json").exists())

        p_sync_ok = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--sync-handoff-config", str(ws_ok)],
        )
        self.assertEqual(p_sync_ok.returncode, 0, msg=p_sync_ok.stderr)
        sync_out = json.loads(p_sync_ok.stdout)
        self.assertTrue(sync_out["verified_readback"])
        self.assertEqual(Path(sync_out["target_handoff_config"]), ws_ok / "handoff_config.json")
        self.assertIn("NewFam", sync_out["added_families"])
        self.assertIn("EmptyFam", sync_out["skipped_empty_source_families"])

    def test_r2_supplement_unicode_cf_reviewer_aliases_and_sync_alias_conflict(self) -> None:
        cfg_file = self.tmp / "r2_supp.json"
        cfg_file.write_text(json.dumps({
            "version": 2,
            "default_port": 4970,
            "default_room": "general",
            "default_order": {"code_and_analysis": ["reviewer-code"], "prose_and_report": ["reviewer-code"]},
            "custom_families": {"LocalLab": ["local-llm", "locallab"]},
            "assistants": {
                "reviewer-code": {
                    "id": "reviewer-code",
                    "uid": "ai-reviewer-code",
                    "name": "CodeRev",
                    "family": "OpenAI",
                    "aliases": ["reviewer-code"],
                    "prompt_fallback": {"agent": "codex", "model": "gpt-5.4", "effort": "high"},
                    "fallbacks": [],
                }
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")

        # 1. Unicode Cf (ZWSP \u200b / SHY \u00ad / BOM \ufeff) rejected across family, alias, reviewer, fallback
        for bad_fam in ("UNKNOWN\u200b", "UNKNOWN\u00ad", "Valid\u200bFam", "\ufeffUNKNOWN"):
            p = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                ["--config", str(cfg_file), "--add-family", bad_fam, "--aliases", "sneakspo"],
            )
            self.assertNotEqual(p.returncode, 0, msg=f"Should reject Cf family {bad_fam!r}")
            self.assertIn("Cf", p.stderr)

        p_bad_fa = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--add-family", "CleanFam", "--aliases", "clean\u200b"],
        )
        self.assertNotEqual(p_bad_fa.returncode, 0)
        self.assertIn("Cf", p_bad_fa.stderr)

        # --add-reviewer --aliases rejects UNKNOWN, fullwidth UNKNOWN, and Cf-obfuscated tokens
        for bad_aliases in ("UNKNOWN", "ok,UNKNOWN", "ok,ＵＮＫＮＯＷＮ", "ok,UNKNOWN\u200b", "ok,good\u00ad", "未知"):
            p_ra = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_file),
                    "--add-reviewer", "rev-x", "--name", "RevX", "--family", "OpenAI",
                    "--agent", "codex", "--model", "gpt-5", "--aliases", bad_aliases,
                ],
            )
            self.assertNotEqual(p_ra.returncode, 0, msg=f"Should reject reviewer aliases {bad_aliases!r}")

        # Cf rejected in reviewer fields & fallback fields
        self.assertNotEqual(
            self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_file),
                    "--add-reviewer", "rev-cf", "--name", "Rev\u200bCF", "--family", "OpenAI",
                    "--agent", "codex", "--model", "gpt-5",
                ],
            ).returncode,
            0,
        )
        self.assertNotEqual(
            self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_file),
                    "--add-fallback", "reviewer-code",
                    "--source", "gw\u200b", "--agent", "codex", "--model", "gpt-5",
                ],
            ).returncode,
            0,
        )

        # trigger_review rejects hand-crafted Cf custom_families and treats UNKNOWN\u200b on card as UNKNOWN
        spoof_cfg = self.tmp / "spoof_cf.json"
        spoof_cfg.write_text(json.dumps({
            "version": 2,
            "default_port": 4970,
            "default_room": "general",
            "default_order": {"code_and_analysis": ["reviewer-code"], "prose_and_report": ["reviewer-code"]},
            "custom_families": {"UNKNOWN\u200b": ["sneakspo"]},
            "assistants": {
                "reviewer-code": {
                    "id": "reviewer-code",
                    "uid": "ai-reviewer-code",
                    "name": "CodeRev",
                    "family": "OpenAI",
                    "prompt_fallback": {"agent": "codex", "model": "gpt-5.4"},
                }
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        ws_cf = self.tmp / "ws_cf_tr"
        (ws_cf / "文档" / "任务卡").mkdir(parents=True)
        (ws_cf / "文档" / "任务卡" / "TCF1_cf.md").write_text(
            make_card_text(
                card_id="TCF1",
                status="🟡待复核",
                exec_line="- 执行方：已完成（工具：CLI｜模型：sneakspo-9b｜家族：【UNKNOWN\u200b】｜日期：2026-12-27）",
            ),
            encoding="utf-8",
            newline="\n",
        )
        p_tr_bad_cfg = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_cf), "--card", "TCF1",
                "--config", str(spoof_cfg), "--state-path", str(self.tmp / "st_cf1.json"),
                "--skip-check", "--dry-run",
            ],
        )
        self.assertNotEqual(p_tr_bad_cfg.returncode, 0)
        self.assertIn("Cf", p_tr_bad_cfg.stderr)

        p_tr_bad_card = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_cf), "--card", "TCF1",
                "--config", str(cfg_file), "--state-path", str(self.tmp / "st_cf2.json"),
                "--skip-check", "--dry-run",
            ],
        )
        self.assertNotEqual(p_tr_bad_card.returncode, 0)
        self.assertIn("UNKNOWN", p_tr_bad_card.stderr)

        # 2. --sync-handoff-config rejects cross-family alias collisions fail-closed without touching target file
        ws_conflict = self.tmp / "ws_sync_conflict"
        ws_conflict.mkdir(parents=True)
        hc_conflict = ws_conflict / "handoff_config.json"
        orig_hc_text = json.dumps(
            {"docs_dir": "文档", "custom_families": {"ExistingLab": ["local-llm"]}},
            ensure_ascii=False,
            indent=2,
        ) + "\n"
        hc_conflict.write_text(orig_hc_text, encoding="utf-8", newline="\n")

        p_sync_conf = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--sync-handoff-config", str(ws_conflict)],
        )
        self.assertNotEqual(p_sync_conf.returncode, 0, msg="Cross-family alias collision must fail-closed")
        self.assertIn("SYNC_ALIAS_CONFLICT", p_sync_conf.stderr)
        self.assertEqual(hc_conflict.read_text(encoding="utf-8"), orig_hc_text)

        # Collision where source alias matches another target family canonical name (case-insensitive)
        ws_name_conf = self.tmp / "ws_sync_name_conflict"
        ws_name_conf.mkdir(parents=True)
        hc_name_conf = ws_name_conf / "handoff_config.json"
        orig_name_text = json.dumps(
            {"custom_families": {"LocalLLM": ["other-alias"], "LocalLabAlias": ["locallab"]}},
            ensure_ascii=False,
            indent=2,
        ) + "\n"
        hc_name_conf.write_text(orig_name_text, encoding="utf-8", newline="\n")
        p_sync_name_conf = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            ["--config", str(cfg_file), "--sync-handoff-config", str(ws_name_conf)],
        )
        self.assertNotEqual(p_sync_name_conf.returncode, 0)
        self.assertIn("SYNC_ALIAS_CONFLICT", p_sync_name_conf.stderr)
        self.assertEqual(hc_name_conf.read_text(encoding="utf-8"), orig_name_text)

    def test_r3_p1_aliases_validation_v1_sources_update_fidelity_and_skill_repo_ancestor_guard(self) -> None:
        # 1. --add-reviewer rejects @UNKNOWN, whitespace-only, empty comma segments, and Cf in --aliases without touching config
        cfg_p = self.tmp / "cfg_r3_mr.json"
        shutil.copy2(EXAMPLE_CONFIG, cfg_p)
        orig_cfg_bytes = cfg_p.read_bytes()
        for bad_aliases in (
            "@UNKNOWN", "@@UNKNOWN", "@ＵＮＫＮＯＷＮ", "   ", "a, ", "a, ,b", "good\u200balias",
            "【@UNKNOWN】", "`@UNKNOWN`", "(@UNKNOWN)", '"@UNKNOWN"', "@@【@UNKNOWN】", "【 @ ＵＮＫＮＯＷＮ 】", "【@】",
        ):
            p_bad = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_p), "--add-reviewer", "r3bad",
                    "--name", "R3Bad", "--family", "OpenAI",
                    "--agent", "pi", "--model", "gpt-6.2-sol",
                    "--aliases", bad_aliases,
                ],
            )
            self.assertNotEqual(p_bad.returncode, 0, msg=f"--aliases {bad_aliases!r} must be rejected")
            self.assertEqual(cfg_p.read_bytes(), orig_cfg_bytes, msg=f"Config mutated on rejected --aliases {bad_aliases!r}")

        # 2. v1 assistant with sources=[a, b]: --add-reviewer --update preserves primary label, effort, and backup source b
        for label_key in ("name", "source"):
            v1_cfg = self.tmp / f"cfg_v1_upd_{label_key}.json"
            v1_cfg.write_text(json.dumps({
                "version": 1,
                "default_port": 4970,
                "assistants": {
                    "v1-rev": {
                        "id": "v1-rev",
                        "uid": "ai-v1-rev",
                        "name": "V1Rev",
                        "family": "OpenAI",
                        "sources": [
                            {label_key: "a", "agent": "pi", "model": "gpt-6.2-sol", "effort": "high", "route": "main-rt"},
                            {label_key: "b", "agent": "codex", "model": "gpt-6.2-sol", "effort": "medium"},
                        ],
                    }
                },
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

            p_upd = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(v1_cfg), "--add-reviewer", "v1-rev", "--update",
                    "--name", "V1Rev", "--family", "OpenAI",
                    "--agent", "pi", "--model", "gpt-6.2-sol",
                ],
            )
            self.assertEqual(p_upd.returncode, 0, msg=p_upd.stderr + p_upd.stdout)
            saved_raw = json.loads(v1_cfg.read_text(encoding="utf-8"))
            saved_entry = saved_raw["assistants"]["v1-rev"]
            self.assertNotIn("sources", saved_entry, msg="Legacy sources key should be migrated cleanly")
            self.assertEqual(saved_entry["source"], "a")
            self.assertEqual(saved_entry["prompt_fallback"]["effort"], "high")
            self.assertEqual(saved_entry["prompt_fallback"]["route"], "main-rt")
            self.assertEqual(len(saved_entry["fallbacks"]), 1)
            self.assertEqual(saved_entry["fallbacks"][0]["source"], "b")
            self.assertEqual(saved_entry["fallbacks"][0]["agent"], "codex")

            # Reload through trigger_review.load_config to verify end-to-end fidelity
            tr_mod = self.load_module(TRIGGER_SCRIPT, f"trigger_review_r3_v1upd_{label_key}")
            loaded = tr_mod.load_config(v1_cfg)
            rev = loaded["assistants"]["v1-rev"]
            self.assertEqual(rev["source"], "a")
            self.assertEqual(rev["prompt_fallback"]["effort"], "high")
            self.assertEqual([fb["source"] for fb in rev["fallbacks"]], ["b"])

        # 3. --sync-handoff-config rejects sandbox skill-repo root AND nested subdirs with 0 files created
        sandbox_repo = self.tmp / "sandbox_skill_repo"
        for sub in ("assets/mirasim", "references/nested/deep", "tests"):
            (sandbox_repo / sub).mkdir(parents=True, exist_ok=True)
        (sandbox_repo / "SKILL.md").write_text("# skill\n", encoding="utf-8", newline="\n")
        (sandbox_repo / "assets" / "handoff_lib.py").write_text("# lib\n", encoding="utf-8", newline="\n")
        (sandbox_repo / "assets" / "协作规矩.md").write_text("# rules\n", encoding="utf-8", newline="\n")

        sync_cfg = self.tmp / "cfg_sync_src.json"
        sync_cfg.write_text(json.dumps({
            "version": 2,
            "custom_families": {"LocalLab": ["local-llm"]},
            "assistants": {},
        }, ensure_ascii=False), encoding="utf-8", newline="\n")

        forbidden_targets = [
            sandbox_repo,
            sandbox_repo / "references",
            sandbox_repo / "references" / "nested" / "deep",
            sandbox_repo / "assets",
            sandbox_repo / "assets" / "mirasim",
            sandbox_repo / "tests",
        ]
        for target in forbidden_targets:
            p_sync = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                ["--config", str(sync_cfg), "--sync-handoff-config", str(target)],
            )
            self.assertNotEqual(p_sync.returncode, 0, msg=f"Forbidden target {target} must be blocked")
            self.assertIn("SKILL_REPO_TARGET_FORBIDDEN", p_sync.stderr + p_sync.stdout)
            self.assertFalse((target / "handoff_config.json").exists(), msg=f"File leaked into {target}")
        self.assertEqual(list(sandbox_repo.rglob("handoff_config.json")), [])

        # 4. Deployed production layout `<fake_home>/.mirasim/tools/manage_reviewers.py` MUST still allow syncing `<fake_home>/my_project`
        fake_home = self.tmp / "fake_home"
        deployed_tools = fake_home / ".mirasim" / "tools"
        deployed_tools.mkdir(parents=True, exist_ok=True)
        deployed_script = deployed_tools / "manage_reviewers.py"
        shutil.copy2(MANAGE_REVIEWERS_SCRIPT, deployed_script)
        user_project = fake_home / "my_project"
        user_project.mkdir(parents=True, exist_ok=True)

        p_dep_ok = self.run_script(
            deployed_script,
            ["--config", str(sync_cfg), "--sync-handoff-config", str(user_project)],
        )
        self.assertEqual(p_dep_ok.returncode, 0, msg=f"Deployed script falsely blocked user workspace under fake_home: {p_dep_ok.stderr}\n{p_dep_ok.stdout}")
        dep_out = json.loads(p_dep_ok.stdout)
        self.assertTrue(dep_out["ok"])
        self.assertTrue(dep_out["verified_readback"])
        synced_hc = json.loads((user_project / "handoff_config.json").read_text(encoding="utf-8"))
        self.assertEqual(synced_hc["custom_families"]["LocalLab"], ["local-llm"])

        # Same deployed script MUST still block sandbox skill-repo root & nested subdir
        for target in (sandbox_repo, sandbox_repo / "references"):
            p_dep_blk = self.run_script(
                deployed_script,
                ["--config", str(sync_cfg), "--sync-handoff-config", str(target)],
            )
            self.assertNotEqual(p_dep_blk.returncode, 0, msg=f"Deployed script must still block {target}")
            self.assertIn("SKILL_REPO_TARGET_FORBIDDEN", p_dep_blk.stderr + p_dep_blk.stdout)
        self.assertEqual(list(sandbox_repo.rglob("handoff_config.json")), [])

    def test_r4_p1_unified_unknown_final_aliases_and_internal_whitespace_block(self) -> None:
        cfg_p = self.tmp / "cfg_r4_mr_unified.json"
        shutil.copy2(EXAMPLE_CONFIG, cfg_p)
        orig_bytes = cfg_p.read_bytes()

        # 1. @UNKNOWN / internal-whitespace variants on --add-reviewer must fail closed
        bad_add_reviewer_cases = [
            ("rid_at_unknown", ["@UNKNOWN", "--name", "Vone", "--family", "OpenAI", "--agent", "pi", "--model", "gpt-6"]),
            ("rid_wrapped_unknown", ["【@UNKNOWN】", "--name", "Vone", "--family", "OpenAI", "--agent", "pi", "--model", "gpt-6"]),
            ("rid_internal_space", ["rev one", "--name", "Vone", "--family", "OpenAI", "--agent", "pi", "--model", "gpt-6"]),
            ("uid_at_unknown", ["rev-u1", "--uid", "@UNKNOWN", "--name", "Vone", "--family", "OpenAI", "--agent", "pi", "--model", "gpt-6"]),
            ("uid_internal_space", ["rev-u2", "--uid", "ai bad", "--name", "Vone", "--family", "OpenAI", "--agent", "pi", "--model", "gpt-6"]),
            ("name_at_unknown", ["rev-n1", "--name", "@UNKNOWN", "--family", "OpenAI", "--agent", "pi", "--model", "gpt-6"]),
            ("name_wrapped_unknown", ["rev-n2", "--name", "【@UNKNOWN】", "--family", "OpenAI", "--agent", "pi", "--model", "gpt-6"]),
            ("agent_at_unknown", ["rev-a1", "--name", "Vone", "--family", "OpenAI", "--agent", "@UNKNOWN", "--model", "gpt-6"]),
            ("agent_internal_space", ["rev-a2", "--name", "Vone", "--family", "OpenAI", "--agent", "p i", "--model", "gpt-6"]),
            ("agent_ideographic_space", ["rev-a3", "--name", "Vone", "--family", "OpenAI", "--agent", "p\u3000i", "--model", "gpt-6"]),
            ("model_internal_space", ["rev-m1", "--name", "Vone", "--family", "OpenAI", "--agent", "pi", "--model", "backup/ swe-2.1"]),
            ("model_at_unknown", ["rev-m2", "--name", "Vone", "--family", "OpenAI", "--agent", "pi", "--model", "@UNKNOWN"]),
        ]
        for label, extra in bad_add_reviewer_cases:
            p = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                ["--config", str(cfg_p), "--add-reviewer", *extra],
            )
            self.assertNotEqual(p.returncode, 0, msg=f"--add-reviewer {label} must fail: {p.stdout}")
            self.assertEqual(cfg_p.read_bytes(), orig_bytes, msg=f"Config mutated on rejected {label}")

        # 2. Inherited @UNKNOWN alias on --update MUST be rejected by final-alias validation
        cfg_inh = self.tmp / "cfg_r4_inherited_unknown.json"
        cfg_inh_data = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
        cfg_inh_data["assistants"]["rev-legacy"] = {
            "id": "rev-legacy",
            "uid": "ai-rev-legacy",
            "name": "RevLegacy",
            "family": "OpenAI",
            "aliases": ["@UNKNOWN", "rev-legacy"],
            "prompt_fallback": {"agent": "pi", "model": "gpt-6", "effort": "high"},
            "fallbacks": [],
        }
        cfg_inh.write_text(json.dumps(cfg_inh_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        orig_inh_bytes = cfg_inh.read_bytes()
        p_inh = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_inh), "--add-reviewer", "rev-legacy", "--update",
                "--name", "Vone", "--family", "OpenAI", "--agent", "pi", "--model", "gpt-6",
            ],
        )
        self.assertNotEqual(p_inh.returncode, 0, msg=f"Inherited @UNKNOWN alias on --update must fail: {p_inh.stdout}")
        self.assertEqual(cfg_inh.read_bytes(), orig_inh_bytes, msg="Config mutated on inherited @UNKNOWN alias")

        # 3. --add-fallback rejects @UNKNOWN and internal whitespace in --agent / --model without mutating config
        bad_add_fallback_cases = [
            ("fb_agent_at_unknown", ["--source", "bk1", "--agent", "@UNKNOWN", "--model", "backup/swe-2.1"]),
            ("fb_agent_internal_space", ["--source", "bk2", "--agent", "p i", "--model", "backup/swe-2.1"]),
            ("fb_agent_ideographic_space", ["--source", "bk3", "--agent", "p\u3000i", "--model", "backup/swe-2.1"]),
            ("fb_model_internal_space", ["--source", "bk4", "--agent", "pi", "--model", "backup/ swe-2.1"]),
            ("fb_model_at_unknown", ["--source", "bk5", "--agent", "pi", "--model", "@UNKNOWN"]),
        ]
        for label, extra in bad_add_fallback_cases:
            p_fb = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                ["--config", str(cfg_p), "--add-fallback", "reviewer-code", *extra],
            )
            self.assertNotEqual(p_fb.returncode, 0, msg=f"--add-fallback {label} must fail: {p_fb.stdout}")
            self.assertEqual(cfg_p.read_bytes(), orig_bytes, msg=f"Config mutated on rejected {label}")

        # 4. Positive control: clean reviewer & fallback succeed and pass trigger_review.load_config
        p_ok = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_p), "--add-reviewer", "rev-vone",
                "--name", "Vone", "--family", "OpenAI", "--agent", "pi", "--model", "gpt-6",
            ],
        )
        self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr + p_ok.stdout)
        p_fb_ok = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_p), "--add-fallback", "rev-vone",
                "--source", "bk-ok", "--agent", "codex", "--model", "backup/gpt-6",
            ],
        )
        self.assertEqual(p_fb_ok.returncode, 0, msg=p_fb_ok.stderr + p_fb_ok.stdout)
        tr_mod = self.load_module(TRIGGER_SCRIPT, "tr_r4_unified_ok")
        loaded = tr_mod.load_config(cfg_p)
        self.assertIn("rev-vone", loaded["assistants"])

    def test_r4_p1_mixed_v1_source_precedence_preserved_on_update(self) -> None:
        v1_mixed = self.tmp / "cfg_r4_v1_mixed.json"
        v1_mixed.write_text(json.dumps({
            "version": 1,
            "default_port": 4970,
            "default_room": "general",
            "default_order": {
                "code_and_analysis": ["v1-mixed"],
                "prose_and_report": ["v1-mixed"],
            },
            "assistants": {
                "v1-mixed": {
                    "id": "v1-mixed",
                    "uid": "ai-v1-mixed",
                    "name": "V1Mixed",
                    "family": "OpenAI",
                    "source": "legacy",
                    "prompt_fallback": {
                        "source": "a",
                        "agent": "pi",
                        "model": "gpt-6.2-sol",
                        "effort": "high",
                        "route": "rt",
                    },
                    "sources": [
                        {"source": "a", "agent": "pi", "model": "gpt-6.2-sol", "effort": "high", "route": "rt"},
                        {"source": "b", "agent": "codex", "model": "gpt-6.2-sol", "effort": "medium"},
                    ],
                }
            },
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

        ws = self.make_workspace(card_id="TR4V1")
        tr_mod = self.load_module(TRIGGER_SCRIPT, "tr_r4_v1_mixed")

        # 1. BEFORE --add-reviewer --update: trigger_review reads primary="a", fallbacks=["b"], effort="high", route="rt"
        before_cfg = tr_mod.load_config(v1_mixed)
        before_rev = before_cfg["assistants"]["v1-mixed"]
        self.assertEqual(before_rev["source"], "a")
        self.assertEqual(before_rev["prompt_fallback"]["source"], "a")
        self.assertEqual(before_rev["prompt_fallback"]["effort"], "high")
        self.assertEqual(before_rev["prompt_fallback"]["route"], "rt")
        self.assertEqual([fb["source"] for fb in before_rev["fallbacks"]], ["b"])

        p_dry_before = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR4V1",
                "--config", str(v1_mixed), "--state-path", str(self.state_dir / "r4_v1_st.json"),
                "--mode", "mcp-lock", "--skip-check", "--dry-run",
            ],
        )
        self.assertEqual(p_dry_before.returncode, 0, msg=p_dry_before.stderr + p_dry_before.stdout)
        d_before = json.loads(p_dry_before.stdout)
        self.assertEqual(d_before["source"], "a")
        self.assertEqual(d_before["mcp_payload_preview"]["args"]["effort"], "high")
        self.assertEqual(d_before["mcp_payload_preview"]["args"]["route"], "rt")

        p_list_before = self.run_script(MANAGE_REVIEWERS_SCRIPT, ["--config", str(v1_mixed), "--list-reviewers"])
        self.assertEqual(p_list_before.returncode, 0, msg=p_list_before.stderr)
        list_item = json.loads(p_list_before.stdout)["reviewers"][0]
        self.assertEqual(list_item["source"], "a")
        self.assertEqual([fb["source"] for fb in list_item["fallbacks"]], ["b"])

        # 2. Run --add-reviewer --update WITHOUT --source (re-passing name/family/agent/model only)
        p_upd = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(v1_mixed), "--add-reviewer", "v1-mixed", "--update",
                "--name", "V1Mixed", "--family", "OpenAI",
                "--agent", "pi", "--model", "gpt-6.2-sol",
            ],
        )
        self.assertEqual(p_upd.returncode, 0, msg=p_upd.stderr + p_upd.stdout)

        saved_raw = json.loads(v1_mixed.read_text(encoding="utf-8"))
        saved_entry = saved_raw["assistants"]["v1-mixed"]
        self.assertNotIn("sources", saved_entry)
        self.assertEqual(saved_entry["source"], "a")
        self.assertEqual(saved_entry["prompt_fallback"]["source"], "a")
        self.assertEqual(saved_entry["prompt_fallback"]["effort"], "high")
        self.assertEqual(saved_entry["prompt_fallback"]["route"], "rt")
        self.assertEqual([fb["source"] for fb in saved_entry["fallbacks"]], ["b"])
        self.assertEqual(saved_entry["fallbacks"][0]["agent"], "codex")

        # 3. AFTER --add-reviewer --update: trigger_review reads IDENTICAL primary="a", fallbacks=["b"], effort="high", route="rt"
        after_cfg = tr_mod.load_config(v1_mixed)
        after_rev = after_cfg["assistants"]["v1-mixed"]
        self.assertEqual(after_rev["source"], "a")
        self.assertEqual(after_rev["prompt_fallback"]["source"], "a")
        self.assertEqual(after_rev["prompt_fallback"]["effort"], "high")
        self.assertEqual(after_rev["prompt_fallback"]["route"], "rt")
        self.assertEqual([fb["source"] for fb in after_rev["fallbacks"]], ["b"])

        p_dry_after = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR4V1",
                "--config", str(v1_mixed), "--state-path", str(self.state_dir / "r4_v1_st.json"),
                "--mode", "mcp-lock", "--skip-check", "--dry-run",
            ],
        )
        self.assertEqual(p_dry_after.returncode, 0, msg=p_dry_after.stderr + p_dry_after.stdout)
        d_after = json.loads(p_dry_after.stdout)
        self.assertEqual(d_after["source"], "a")
        self.assertEqual(d_after["mcp_payload_preview"]["args"]["effort"], "high")
        self.assertEqual(d_after["mcp_payload_preview"]["args"]["route"], "rt")

        p_fb_after = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR4V1",
                "--config", str(v1_mixed), "--state-path", str(self.state_dir / "r4_v1_st.json"),
                "--mode", "mcp-lock", "--fallback-source", "b", "--skip-check", "--dry-run",
            ],
        )
        self.assertEqual(p_fb_after.returncode, 0, msg=p_fb_after.stderr + p_fb_after.stdout)
        d_fb_after = json.loads(p_fb_after.stdout)
        self.assertEqual(d_fb_after["source"], "b")
        self.assertEqual(d_fb_after["mcp_payload_preview"]["args"]["agent"], "codex")

    def test_r5_update_and_add_fallback_revalidate_inherited_fallbacks_fail_closed(self) -> None:
        base_data = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))

        tainted_cases: list[tuple[str, object]] = [
            ("agent_space", [{"source": "backup-gateway", "agent": "p i", "model": "backup/swe-2.1", "effort": "high"}]),
            ("agent_at_unknown", [{"source": "backup-gateway", "agent": "@UNKNOWN", "model": "backup/swe-2.1", "effort": "high"}]),
            ("model_at_unknown", [{"source": "backup-gateway", "agent": "pi", "model": "@UNKNOWN", "effort": "high"}]),
            ("model_space", [{"source": "backup-gateway", "agent": "pi", "model": "bad model", "effort": "high"}]),
            ("model_family_mismatch", [{"source": "backup-gateway", "agent": "pi", "model": "claude-4", "effort": "high"}]),
            ("family_mismatch", [{"source": "backup-gateway", "agent": "pi", "model": "backup/swe-2.1", "family": "OpenAI", "effort": "high"}]),
            ("family_at_unknown", [{"source": "backup-gateway", "agent": "pi", "model": "backup/swe-2.1", "family": "@UNKNOWN", "effort": "high"}]),
            ("source_at_unknown", [{"source": "@UNKNOWN", "agent": "pi", "model": "backup/swe-2.1", "effort": "high"}]),
            ("non_dict_fallback", ["not-a-dict"]),
            ("non_list_fallbacks", {"source": "backup-gateway", "agent": "pi", "model": "backup/swe-2.1"}),
        ]

        # 1. --add-reviewer reviewer-code --update rejects every tainted inherited fallback and keeps file byte-for-byte unchanged
        for label, tainted_fb in tainted_cases:
            cfg = json.loads(json.dumps(base_data))
            cfg["assistants"]["reviewer-code"]["fallbacks"] = tainted_fb
            cfg_p = self.tmp / f"cfg_r5_upd_{label}.json"
            raw_before = (json.dumps(cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            cfg_p.write_bytes(raw_before)

            p_upd = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_p),
                    "--add-reviewer", "reviewer-code", "--update",
                    "--name", "CodeReviewer", "--family", "Cognition",
                    "--agent", "pi", "--model", "pi-native:devin/swe-2.1",
                ],
            )
            self.assertNotEqual(
                p_upd.returncode, 0,
                msg=f"R5 --update must reject tainted inherited fallback {label}: {p_upd.stdout}\n{p_upd.stderr}",
            )
            self.assertEqual(
                cfg_p.read_bytes(), raw_before,
                msg=f"R5 --update mutated config on rejected tainted fallback {label}",
            )

        # 2. --add-fallback rejects when config already contains a tainted sibling fallback, leaving file byte-for-byte unchanged
        for label, tainted_fb in tainted_cases:
            cfg = json.loads(json.dumps(base_data))
            cfg["assistants"]["reviewer-code"]["fallbacks"] = tainted_fb
            cfg_p = self.tmp / f"cfg_r5_addfb_{label}.json"
            raw_before = (json.dumps(cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            cfg_p.write_bytes(raw_before)

            p_addfb = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_p),
                    "--add-fallback", "reviewer-code",
                    "--source", "extra-gateway",
                    "--agent", "pi", "--model", "extra/swe-2.1",
                ],
            )
            self.assertNotEqual(
                p_addfb.returncode, 0,
                msg=f"R5 --add-fallback must reject tainted sibling fallback {label}: {p_addfb.stdout}\n{p_addfb.stderr}",
            )
            self.assertEqual(
                cfg_p.read_bytes(), raw_before,
                msg=f"R5 --add-fallback mutated config on rejected tainted sibling {label}",
            )

        # 3. Positive control: valid config succeeds for both --update and --add-fallback
        clean_p = self.tmp / "cfg_r5_clean.json"
        shutil.copy2(EXAMPLE_CONFIG, clean_p)
        p_ok_upd = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(clean_p),
                "--add-reviewer", "reviewer-code", "--update",
                "--name", "CodeReviewer", "--family", "Cognition",
                "--agent", "pi", "--model", "pi-native:devin/swe-2.1",
            ],
        )
        self.assertEqual(p_ok_upd.returncode, 0, msg=p_ok_upd.stdout + p_ok_upd.stderr)
        p_ok_fb = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(clean_p),
                "--add-fallback", "reviewer-code",
                "--source", "extra-gateway",
                "--agent", "pi", "--model", "extra/swe-2.1",
            ],
        )
        self.assertEqual(p_ok_fb.returncode, 0, msg=p_ok_fb.stdout + p_ok_fb.stderr)

    def test_r6_inherited_unknown_model_without_family_rejected_on_write(self) -> None:
        base_data = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))

        # 1. Mutate v2 reviewer-prose second fallback (index 1, backup-gateway) model to "other-model" without valid family
        bad_fb_variants: list[tuple[str, dict]] = [
            ("fb1_no_family", {"model": "other-model"}),
            ("fb1_proxy_no_family", {"model": "proxy/other-model"}),
            ("fb1_empty_family", {"model": "other-model", "family": ""}),
            ("fb1_none_family", {"model": "other-model", "family": None}),
            ("fb1_unknown_family", {"model": "other-model", "family": "UNKNOWN"}),
        ]
        for label, patch in bad_fb_variants:
            cfg = json.loads(json.dumps(base_data))
            fb1 = cfg["assistants"]["reviewer-prose"]["fallbacks"][1]
            fb1.pop("family", None)
            fb1.update(patch)
            cfg_p = self.tmp / f"cfg_r6_{label}.json"
            raw_before = (json.dumps(cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            cfg_p.write_bytes(raw_before)

            # --add-reviewer reviewer-prose --update must reject and preserve file bytes
            p_upd = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_p),
                    "--add-reviewer", "reviewer-prose", "--update",
                    "--name", "ProseReviewer", "--family", "DeepSeek",
                    "--agent", "pi", "--model", "deepseek-flash",
                ],
            )
            self.assertNotEqual(
                p_upd.returncode, 0,
                msg=f"R6 --update must reject unknown inherited fallback ({label}): {p_upd.stdout}\n{p_upd.stderr}",
            )
            self.assertEqual(
                cfg_p.read_bytes(), raw_before,
                msg=f"R6 --update mutated config on rejected unknown inherited fallback ({label})",
            )

            # Adding another valid fallback must also reject and preserve file bytes
            p_addfb = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_p),
                    "--add-fallback", "reviewer-prose",
                    "--source", "extra-gateway",
                    "--agent", "pi", "--model", "extra/deepseek-flash",
                ],
            )
            self.assertNotEqual(
                p_addfb.returncode, 0,
                msg=f"R6 --add-fallback must reject config with unknown sibling fallback ({label}): {p_addfb.stdout}\n{p_addfb.stderr}",
            )
            self.assertEqual(
                cfg_p.read_bytes(), raw_before,
                msg=f"R6 --add-fallback mutated config on rejected unknown sibling fallback ({label})",
            )

        # 2. Mutate primary prompt_fallback.model = "other-model" without family -> --add-fallback rejects & preserves file bytes
        cfg_prim = json.loads(json.dumps(base_data))
        cfg_prim["assistants"]["reviewer-prose"]["prompt_fallback"]["model"] = "other-model"
        cfg_prim["assistants"]["reviewer-prose"]["prompt_fallback"].pop("family", None)
        cfg_prim_p = self.tmp / "cfg_r6_primary_unknown.json"
        raw_prim_before = (json.dumps(cfg_prim, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        cfg_prim_p.write_bytes(raw_prim_before)

        p_prim_fb = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_prim_p),
                "--add-fallback", "reviewer-prose",
                "--source", "extra-gateway",
                "--agent", "pi", "--model", "extra/deepseek-flash",
            ],
        )
        self.assertNotEqual(
            p_prim_fb.returncode, 0,
            msg=f"R6 --add-fallback must reject unknown primary model without family: {p_prim_fb.stdout}\n{p_prim_fb.stderr}",
        )
        self.assertEqual(cfg_prim_p.read_bytes(), raw_prim_before)

        # 3. Positive control A: repair broken fallback via --add-fallback --update --family DeepSeek, then trigger_review --fallback-source 1
        cfg_fix = json.loads(json.dumps(base_data))
        cfg_fix["assistants"]["reviewer-prose"]["fallbacks"][1]["model"] = "other-model"
        cfg_fix["assistants"]["reviewer-prose"]["fallbacks"][1].pop("family", None)
        cfg_fix_p = self.tmp / "cfg_r6_fix_cli.json"
        cfg_fix_p.write_text(json.dumps(cfg_fix, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

        p_fix = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_fix_p),
                "--add-fallback", "reviewer-prose", "--update",
                "--source", "backup-gateway",
                "--agent", "pi", "--model", "other-model",
                "--family", "DeepSeek",
            ],
        )
        self.assertEqual(p_fix.returncode, 0, msg=p_fix.stdout + p_fix.stderr)
        fixed_data = json.loads(cfg_fix_p.read_text(encoding="utf-8"))
        self.assertEqual(fixed_data["assistants"]["reviewer-prose"]["fallbacks"][1]["family"], "DeepSeek")

        # Subsequent --add-reviewer --update and --add-fallback also pass cleanly
        p_upd_ok = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_fix_p),
                "--add-reviewer", "reviewer-prose", "--update",
                "--name", "ProseReviewer", "--family", "DeepSeek",
                "--agent", "pi", "--model", "deepseek-flash",
            ],
        )
        self.assertEqual(p_upd_ok.returncode, 0, msg=p_upd_ok.stdout + p_upd_ok.stderr)

        # trigger_review.py --fallback-source 1 accepts the repaired fallback cleanly
        ws = self.make_workspace(
            card_id="TR6MR",
            card_text=make_card_text(
                card_id="TR6MR",
                status="🟡待复核",
                override_reviewer="@ProseReviewer",
            ),
        )
        p_tr = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR6MR",
                "--config", str(cfg_fix_p),
                "--state-path", str(self.state_dir / "tr_r6_mr_state.json"),
                "--mode", "mcp-lock", "--fallback-source", "1",
                "--skip-check", "--dry-run",
            ],
        )
        self.assertEqual(p_tr.returncode, 0, msg=p_tr.stdout + p_tr.stderr)
        d_tr = json.loads(p_tr.stdout)
        self.assertEqual(d_tr["source"], "backup-gateway")
        self.assertEqual(d_tr["mcp_payload_preview"]["args"]["model"], "other-model")

        # 4. Positive control B: pre-populated matching family="DeepSeek" on fallbacks[1] passes --update & --add-fallback & trigger_review
        cfg_pre = json.loads(json.dumps(base_data))
        cfg_pre["assistants"]["reviewer-prose"]["fallbacks"][1]["model"] = "other-model"
        cfg_pre["assistants"]["reviewer-prose"]["fallbacks"][1]["family"] = "DeepSeek"
        cfg_pre_p = self.tmp / "cfg_r6_pre_family.json"
        cfg_pre_p.write_text(json.dumps(cfg_pre, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

        p_pre_fb = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_pre_p),
                "--add-fallback", "reviewer-prose",
                "--source", "extra-gateway",
                "--agent", "pi", "--model", "extra/deepseek-flash",
            ],
        )
        self.assertEqual(p_pre_fb.returncode, 0, msg=p_pre_fb.stdout + p_pre_fb.stderr)
        p_tr2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR6MR",
                "--config", str(cfg_pre_p),
                "--state-path", str(self.state_dir / "tr_r6_mr_state2.json"),
                "--mode", "mcp-lock", "--fallback-source", "1",
                "--skip-check", "--dry-run",
            ],
        )
        self.assertEqual(p_tr2.returncode, 0, msg=p_tr2.stdout + p_tr2.stderr)
        self.assertEqual(json.loads(p_tr2.stdout)["mcp_payload_preview"]["args"]["model"], "other-model")

    def test_r7_use_assistant_missing_or_null_model_rejected_on_write(self) -> None:
        base_data = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
        missing_model_cases: list[tuple[str, str, object]] = [
            ("absent", "pop", None),
            ("null", "set", None),
            ("empty", "set", ""),
            ("spaces", "set", "   "),
            ("unknown_no_family", "set", "other-model"),
        ]

        # 1. Inherited fallback[1] with use_assistant=True, assistant="ai-reviewer-prose", missing/null/empty/unknown model
        for label, op, val in missing_model_cases:
            cfg = json.loads(json.dumps(base_data))
            fb1 = cfg["assistants"]["reviewer-prose"]["fallbacks"][1]
            fb1["use_assistant"] = True
            fb1["assistant"] = "ai-reviewer-prose"
            fb1.pop("family", None)
            if op == "pop":
                fb1.pop("model", None)
            else:
                fb1["model"] = val
            cfg_p = self.tmp / f"cfg_r7_fb1_{label}.json"
            raw_before = (json.dumps(cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            cfg_p.write_bytes(raw_before)

            p_upd = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_p),
                    "--add-reviewer", "reviewer-prose", "--update",
                    "--name", "NewReviewer", "--family", "DeepSeek",
                    "--agent", "pi", "--model", "deepseek-flash",
                ],
            )
            self.assertNotEqual(
                p_upd.returncode, 0,
                msg=f"R7 --update must reject use_assistant=True fallback with {label} model: {p_upd.stdout}\n{p_upd.stderr}",
            )
            self.assertEqual(cfg_p.read_bytes(), raw_before, msg=f"R7 --update mutated file on {label}")

            p_addfb = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_p),
                    "--add-fallback", "reviewer-prose",
                    "--source", "extra-gateway",
                    "--agent", "pi", "--model", "extra/deepseek-flash",
                ],
            )
            self.assertNotEqual(
                p_addfb.returncode, 0,
                msg=f"R7 --add-fallback must reject use_assistant=True sibling fallback with {label} model: {p_addfb.stdout}\n{p_addfb.stderr}",
            )
            self.assertEqual(cfg_p.read_bytes(), raw_before, msg=f"R7 --add-fallback mutated file on {label}")

        # 2. Primary prompt_fallback with use_assistant=True, assistant="ai-reviewer-prose", missing/null/empty/unknown model
        for label, op, val in missing_model_cases:
            cfg = json.loads(json.dumps(base_data))
            pf = cfg["assistants"]["reviewer-prose"]["prompt_fallback"]
            pf["use_assistant"] = True
            pf["assistant"] = "ai-reviewer-prose"
            pf.pop("family", None)
            if op == "pop":
                pf.pop("model", None)
            else:
                pf["model"] = val
            cfg_p = self.tmp / f"cfg_r7_prim_{label}.json"
            raw_before = (json.dumps(cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            cfg_p.write_bytes(raw_before)

            p_addfb = self.run_script(
                MANAGE_REVIEWERS_SCRIPT,
                [
                    "--config", str(cfg_p),
                    "--add-fallback", "reviewer-prose",
                    "--source", "extra-gateway",
                    "--agent", "pi", "--model", "extra/deepseek-flash",
                ],
            )
            self.assertNotEqual(
                p_addfb.returncode, 0,
                msg=f"R7 --add-fallback must reject use_assistant=True primary with {label} model: {p_addfb.stdout}\n{p_addfb.stderr}",
            )
            self.assertEqual(cfg_p.read_bytes(), raw_before, msg=f"R7 --add-fallback mutated primary file on {label}")

        # 3. Positive controls: restoring valid model="deepseek-flash" with use_assistant=True passes write & trigger_review
        ws = self.make_workspace(
            card_id="TR7UA",
            card_text=make_card_text(
                card_id="TR7UA",
                status="🟡待复核",
                override_reviewer="@ProseReviewer",
            ),
        )
        cfg_ok = json.loads(json.dumps(base_data))
        cfg_ok["assistants"]["reviewer-prose"]["prompt_fallback"]["use_assistant"] = True
        cfg_ok["assistants"]["reviewer-prose"]["prompt_fallback"]["assistant"] = "ai-reviewer-prose"
        cfg_ok["assistants"]["reviewer-prose"]["prompt_fallback"]["model"] = "deepseek-flash"
        cfg_ok["assistants"]["reviewer-prose"]["fallbacks"][1]["use_assistant"] = True
        cfg_ok["assistants"]["reviewer-prose"]["fallbacks"][1]["assistant"] = "ai-reviewer-prose"
        cfg_ok["assistants"]["reviewer-prose"]["fallbacks"][1]["model"] = "deepseek-flash"
        cfg_ok_p = self.tmp / "cfg_r7_ok.json"
        cfg_ok_p.write_text(json.dumps(cfg_ok, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

        p_ok_upd = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_ok_p),
                "--add-reviewer", "reviewer-prose", "--update",
                "--name", "NewReviewer", "--family", "DeepSeek",
                "--agent", "pi", "--model", "deepseek-flash",
            ],
        )
        self.assertEqual(p_ok_upd.returncode, 0, msg=p_ok_upd.stdout + p_ok_upd.stderr)

        p_ok_fb = self.run_script(
            MANAGE_REVIEWERS_SCRIPT,
            [
                "--config", str(cfg_ok_p),
                "--add-fallback", "reviewer-prose",
                "--source", "extra-gateway",
                "--agent", "pi", "--model", "extra/deepseek-flash",
            ],
        )
        self.assertEqual(p_ok_fb.returncode, 0, msg=p_ok_fb.stdout + p_ok_fb.stderr)

        for sel_args, expect_src in (
            ([], "primary-gateway"),
            (["--fallback-source", "1"], "backup-gateway"),
        ):
            p_tr = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TR7UA",
                    "--config", str(cfg_ok_p),
                    "--state-path", str(self.state_dir / f"tr_r7_ua_{expect_src}.json"),
                    "--mode", "mcp-lock", *sel_args,
                    "--skip-check", "--dry-run",
                ],
            )
            self.assertEqual(p_tr.returncode, 0, msg=f"Positive control {expect_src} failed: {p_tr.stdout}\n{p_tr.stderr}")
            d_tr = json.loads(p_tr.stdout)
            self.assertEqual(d_tr["source"], expect_src)
            self.assertEqual(d_tr["mcp_payload_preview"]["args"]["model"], "deepseek-flash")


class TestManageSessions(MirasimToolsTestBase):
    def test_five_guardrails_real_default_ledgers_dry_run_apply_delete_archive(self) -> None:
        ws = self.tmp / "ws_sessions"
        other_ws = self.tmp / "ws_other_project"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        other_ws.mkdir(parents=True)

        # Create 3 cards: T1 (✅已收口), T2 (🗄️作废), T3 (⏳执行中 — open!)
        (ws / "文档" / "任务卡" / "T1_done.md").write_text(make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n")
        (ws / "文档" / "任务卡" / "T2_voided.md").write_text(make_card_text(card_id="T2", status="🗄️作废"), encoding="utf-8", newline="\n")
        (ws / "文档" / "任务卡" / "T3_open.md").write_text(make_card_text(card_id="T3", status="⏳执行中"), encoding="utf-8", newline="\n")

        # Write REAL default ledger filenames expected by dispatch_executor.py & trigger_review.py!
        disp_ledger_path = self.state_dir / "executor-dispatcher-state.json"
        rev_ledger_path = self.state_dir / "review-dispatcher-state.json"

        disp_ledger_path.write_text(json.dumps({
            "version": 1,
            "records": {
                "fp_t1_closed": {
                    "fp": "fp_t1_closed", "card_id": "T1", "workspace": str(ws),
                    "status": "success", "sessionKey": "antigravity:t1-exec-closed", "client_ref": "disp-t1-1",
                },
                "fp_t2_void_card": {
                    "fp": "fp_t2_void_card", "card_id": "T2", "workspace": str(ws),
                    "status": "success", "sessionKey": "antigravity:t2-exec-voidcard", "client_ref": "disp-t2-1",
                },
                "fp_t3_open_active": {
                    "fp": "fp_t3_open_active", "card_id": "T3", "workspace": str(ws),
                    "status": "success", "sessionKey": "antigravity:t3-exec-open", "client_ref": "disp-t3-cur",
                    "history": [
                        {"fp": "fp_t3_old", "card_id": "T3", "status": "superseded", "sessionKey": "antigravity:t3-exec-superseded", "client_ref": "disp-t3-old"}
                    ],
                },
                "fp_t3_worktree": {
                    "fp": "fp_t3_worktree", "card_id": "T1", "workspace": str(ws),
                    "status": "voided", "sessionKey": "antigravity:t1-has-worktree", "client_ref": "disp-t1-wt",
                },
                "fp_t1_di_fail": {
                    "fp": "fp_t1_di_fail", "card_id": "T1", "workspace": str(ws),
                    "status": "success", "sessionKey": "antigravity:t1-di-fail", "client_ref": "disp-t1-dif",
                },
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        rev_ledger_path.write_text(json.dumps({
            "triggered": {
                "rfp_t1_rev": {
                    "card": "T1", "workspace": str(ws), "status": "success",
                    "sessionKey": "pi:t1-rev-closed", "client_ref": "rev-t1-1",
                },
                "rfp_t3_running": {
                    "card": "T1", "workspace": str(ws), "status": "success",
                    "sessionKey": "pi:t1-still-running", "client_ref": "rev-t1-run",
                },
                "rfp_t3_inter": {
                    "card": "T1", "workspace": str(ws), "status": "success",
                    "sessionKey": "pi:t1-pending-inter", "client_ref": "rev-t1-int",
                },
            }
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        sessions_fixture = [
            # Guardrail 1 protections
            {"sessionKey": "antigravity:coord-self", "workdir": str(ws), "phase": "completed"},
            {"sessionKey": "antigravity:parent-hub", "workdir": str(ws), "phase": "completed", "spawnedFrom": "antigravity:coord-self"},
            {"sessionKey": "antigravity:top-human", "workdir": str(ws), "phase": "completed"},
            {"sessionKey": "antigravity:other-ws-child", "workdir": str(other_ws), "phase": "completed", "spawnedFrom": "antigravity:coord-self"},
            # Guardrail 2 protections (running / streaming / pending interactions)
            {"sessionKey": "pi:t1-still-running", "workdir": str(ws), "phase": "streaming", "running": True, "spawnedFrom": "antigravity:parent-hub"},
            {"sessionKey": "pi:t1-pending-inter", "workdir": str(ws), "phase": "completed", "interactions": [{"id": "q1"}], "spawnedFrom": "antigravity:parent-hub"},
            # Guardrail 3 protections (open card active + unlinked child)
            {"sessionKey": "antigravity:t3-exec-open", "workdir": str(ws), "phase": "completed", "spawnedFrom": "antigravity:parent-hub"},
            {"sessionKey": "antigravity:unlinked-child", "workdir": str(ws), "phase": "completed", "spawnedFrom": "antigravity:parent-hub"},
            # Guardrail 4 protections (worktreePath != null & delete-info failure)
            {"sessionKey": "antigravity:t1-has-worktree", "workdir": str(ws), "phase": "completed", "spawnedFrom": "antigravity:parent-hub"},
            {"sessionKey": "antigravity:t1-di-fail", "workdir": str(ws), "phase": "completed", "spawnedFrom": "antigravity:parent-hub"},
            # Valid cleanup candidates (closed T1 exec + closed T1 rev + voided T2 + superseded T3 history)
            {"sessionKey": "antigravity:t1-exec-closed", "workdir": str(ws), "phase": "completed", "spawnedFrom": "antigravity:parent-hub"},
            {"sessionKey": "pi:t1-rev-closed", "workdir": str(ws), "phase": "incomplete", "spawnedFrom": "antigravity:parent-hub"},
            {"sessionKey": "antigravity:t2-exec-voidcard", "workdir": str(ws), "phase": "failed", "spawnedFrom": "antigravity:parent-hub"},
            {"sessionKey": "antigravity:t3-exec-superseded", "workdir": str(ws), "phase": "completed", "spawnedFrom": "antigravity:parent-hub"},
        ]
        self.set_behavior({
            "sessions": sessions_fixture,
            "worktree_map": {"antigravity:t1-has-worktree": str(self.tmp / "wt_checkout")},
            "delete_info_fail_keys": ["antigravity:t1-di-fail"],
        })

        # 1. Default --dry-run (no mutation, still calls delete-info for every guardrail 1-3 candidate)
        p_dry = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws),
                "--state-dir", str(self.state_dir),
                "--current-session", "antigravity:coord-self",
                "--mirasim-bin", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_dry.returncode, 0, msg=p_dry.stderr + p_dry.stdout)
        dry = json.loads(p_dry.stdout)
        self.assertTrue(dry["ok"])
        self.assertEqual(dry["mode"], "dry-run")
        self.assertEqual(dry["action"], "delete")
        self.assertEqual(dry["executed"], [])

        cand_keys = {c["sessionKey"] for c in dry["candidates"]}
        self.assertEqual(
            cand_keys,
            {
                "antigravity:t1-exec-closed",
                "pi:t1-rev-closed",
                "antigravity:t2-exec-voidcard",
                "antigravity:t3-exec-superseded",
            },
        )
        prot_map = {p["sessionKey"]: p["reason"] for p in dry["protected"]}
        self.assertEqual(prot_map["antigravity:coord-self"], "current_session")
        self.assertEqual(prot_map["antigravity:parent-hub"], "is_parent_session")
        self.assertEqual(prot_map["antigravity:top-human"], "top_level_session")
        self.assertEqual(prot_map["antigravity:other-ws-child"], "other_workspace")
        self.assertEqual(prot_map["pi:t1-still-running"], "active_session")
        self.assertEqual(prot_map["pi:t1-pending-inter"], "pending_interactions")
        self.assertEqual(prot_map["antigravity:t3-exec-open"], "open_card_active_session")
        self.assertEqual(prot_map["antigravity:unlinked-child"], "unlinked_session")
        self.assertEqual(prot_map["antigravity:t1-has-worktree"], "has_worktree")
        self.assertEqual(prot_map["antigravity:t1-di-fail"], "delete_info_failed")

        # Confirm zero delete/archive calls happened during dry-run
        calls_dry = self.read_mock_calls()
        self.assertFalse(any("delete" in c["args"] or "archive" in c["args"] for c in calls_dry))

        # 2. --apply --card T1 --purge-native -> deletes ONLY T1 candidates with --purge-native and NEVER --remove-worktree
        p_app = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--apply", "--card", "T1", "--purge-native",
                "--state-dir", str(self.state_dir),
                "--current-session", "antigravity:coord-self",
                "--mirasim-bin", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_app.returncode, 0, msg=p_app.stderr + p_app.stdout)
        app = json.loads(p_app.stdout)
        self.assertTrue(app["ok"])
        self.assertEqual(app["mode"], "apply")
        self.assertEqual({e["sessionKey"] for e in app["executed"]}, {"antigravity:t1-exec-closed", "pi:t1-rev-closed"})
        for e in app["executed"]:
            self.assertTrue(e["purge_native"])
            self.assertFalse(e["result"]["removeWorktree"])

        # 3. --action archive works with --apply, and rejects --purge-native
        p_bad_arch = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--apply", "--action", "archive", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ],
        )
        self.assertNotEqual(p_bad_arch.returncode, 0)

        p_arch = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--apply", "--action", "archive", "--card", "T2",
                "--state-dir", str(self.state_dir),
                "--current-session", "antigravity:coord-self",
                "--mirasim-bin", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_arch.returncode, 0, msg=p_arch.stderr)
        arch = json.loads(p_arch.stdout)
        self.assertEqual({e["sessionKey"] for e in arch["executed"]}, {"antigravity:t2-exec-voidcard"})
        self.assertEqual(arch["executed"][0]["action"], "archive")

    def test_e2e_real_dispatch_and_review_void_force_history_into_manage_sessions(self) -> None:
        """E2E regression for Defect #1: real history[] snapshots written by dispatch_executor --void
        (success->voided & pending->voided) and trigger_review --void / --force must NOT cause
        manage_sessions.py to misclassify obsolete sessions as active or ledger_pending."""
        ws = self.make_workspace(
            card_id="TE2E1",
            card_text=make_card_text(card_id="TE2E1", status="⬜可派"),
        )
        (ws / "文档" / "任务卡" / "TE2E2_测试卡.md").write_text(
            make_card_text(card_id="TE2E2", status="⬜可派"), encoding="utf-8", newline="\n"
        )
        (ws / "文档" / "任务卡" / "TE2E3_测试卡.md").write_text(
            make_card_text(card_id="TE2E3", status="🟡待复核"), encoding="utf-8", newline="\n"
        )
        (ws / "文档" / "任务卡" / "TE2E4_测试卡.md").write_text(
            make_card_text(card_id="TE2E4", status="🟡待复核"), encoding="utf-8", newline="\n"
        )

        # Repro A: real dispatch_executor CLI success -> --void (history[0].status == "success") on open card
        self.set_behavior({"prompt_session_key": "antigravity:e2e-disp-void-ok"})
        d_a = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TE2E1",
                "--agent", "antigravity", "--model", "gemini-4-neon", "--effort", "high",
                "--mode", "cli", "--dry-run",
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        c_a = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TE2E1",
                "--confirm-nonce", d_a["nonce"],
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        self.assertEqual(c_a["action"], "DISPATCHED")
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--void", c_a["fp"], "--reason", "repro A void after success", "--state-dir", str(self.state_dir)],
        ).returncode, 0)

        # Repro B: real dispatch_executor mcp-lock pending -> --void (history[0].status == "pending") on open card
        d_b = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TE2E2",
                "--agent", "antigravity", "--model", "gemini-4-neon", "--effort", "high",
                "--mode", "mcp-lock", "--dry-run",
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        c_b = json.loads(self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TE2E2",
                "--confirm-nonce", d_b["nonce"],
                "--state-dir", str(self.state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        ).stdout)
        self.assertEqual(c_b["action"], "LOCKED_FOR_MCP")
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--void", c_b["fp"], "--reason", "repro B void while pending", "--state-dir", str(self.state_dir)],
        ).returncode, 0)

        # Repro C1: real trigger_review --mode prompt -> --force (pushes prior review into history[] with status="success")
        rev_ledger = self.state_dir / "review-dispatcher-state.json"
        self.set_behavior({"prompt_session_key": "pi:e2e-rev-superseded"})
        p_r1 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TE2E3",
                "--mode", "prompt", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(rev_ledger), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_r1.returncode, 0, msg=p_r1.stderr)
        self.set_behavior({"prompt_session_key": "pi:e2e-rev-active-live"})
        p_r2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TE2E3",
                "--mode", "prompt", "--force", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(rev_ledger), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_r2.returncode, 0, msg=p_r2.stderr)

        # Repro C2: real trigger_review --mode prompt -> --void (history[0].status == "success") on open card
        self.set_behavior({"prompt_session_key": "pi:e2e-rev-voided"})
        p_rv = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TE2E4",
                "--mode", "prompt", "--skip-check",
                "--config", str(self.config_path),
                "--state-path", str(rev_ledger), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_rv.returncode, 0, msg=p_rv.stderr)
        rv_fp = json.loads(p_rv.stdout)["fingerprint"]
        self.assertEqual(self.run_script(
            TRIGGER_SCRIPT,
            ["--void", rv_fp, "--reason", "repro C2 void review", "--state-path", str(rev_ledger)],
        ).returncode, 0)

        # Now feed ALL real sessions into manage_sessions.py using default state-dir discovery!
        self.set_behavior({
            "sessions": [
                {"sessionKey": "antigravity:coord-e2e", "workdir": str(ws), "phase": "completed"},
                {"sessionKey": "antigravity:e2e-disp-void-ok", "workdir": str(ws), "phase": "completed", "clientRef": c_a["client_ref"], "spawnedFrom": "antigravity:coord-e2e"},
                {"sessionKey": "antigravity:e2e-disp-pending-void", "workdir": str(ws), "phase": "completed", "clientRef": c_b["client_ref"], "spawnedFrom": "antigravity:coord-e2e"},
                {"sessionKey": "pi:e2e-rev-superseded", "workdir": str(ws), "phase": "completed", "spawnedFrom": "antigravity:coord-e2e"},
                {"sessionKey": "pi:e2e-rev-active-live", "workdir": str(ws), "phase": "completed", "spawnedFrom": "antigravity:coord-e2e"},
                {"sessionKey": "pi:e2e-rev-voided", "workdir": str(ws), "phase": "completed", "spawnedFrom": "antigravity:coord-e2e"},
            ]
        })

        p_ms = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws),
                "--state-dir", str(self.state_dir),
                "--current-session", "antigravity:coord-e2e",
                "--mirasim-bin", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_ms.returncode, 0, msg=p_ms.stderr + p_ms.stdout)
        ms_out = json.loads(p_ms.stdout)
        cand_keys = {c["sessionKey"] for c in ms_out["candidates"]}
        self.assertEqual(
            cand_keys,
            {
                "antigravity:e2e-disp-void-ok",
                "antigravity:e2e-disp-pending-void",
                "pi:e2e-rev-superseded",
                "pi:e2e-rev-voided",
            },
            msg=f"Unexpected candidates/protected: {ms_out}",
        )
        prot_map = {p["sessionKey"]: p["reason"] for p in ms_out["protected"]}
        self.assertEqual(prot_map.get("pi:e2e-rev-active-live"), "open_card_active_session")

        # Verify explicit --card TE2E2 also selects pending->voided session (never blocked as ledger_pending)
        p_card = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TE2E2",
                "--state-dir", str(self.state_dir),
                "--current-session", "antigravity:coord-e2e",
                "--mirasim-bin", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_card.returncode, 0, msg=p_card.stderr)
        card_out = json.loads(p_card.stdout)
        self.assertEqual({c["sessionKey"] for c in card_out["candidates"]}, {"antigravity:e2e-disp-pending-void"})

    def _run_ms_clean_env(self, args: list[str], extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        return self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            args,
            extra_env=extra_env,
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )

    def _write_ms_ledgers(self, disp_records: dict, rev_records: dict | None = None) -> None:
        (self.state_dir / "executor-dispatcher-state.json").write_text(
            json.dumps({"version": 1, "records": disp_records}, ensure_ascii=False, indent=2),
            encoding="utf-8",
            newline="\n",
        )
        if rev_records is not None:
            (self.state_dir / "review-dispatcher-state.json").write_text(
                json.dumps({"triggered": rev_records}, ensure_ascii=False, indent=2),
                encoding="utf-8",
                newline="\n",
            )

    def test_r2_p0_strict_ledger_binding_dual_current_session_and_unsettled(self) -> None:
        ws = self.tmp / "ws_r2_ms1"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        (ws / "文档" / "任务卡" / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        self._write_ms_ledgers({
            "fp_bound": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "antigravity:real-child", "client_ref": "ref-good"},
            "fp_unbound": {"card_id": "T1", "workspace": str(ws), "status": "voided", "sessionKey": None, "client_ref": "ref-unbound"},
            "fp_top_skey": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "antigravity:top-explicit-skey", "client_ref": "ref-top-skey"},
            "fp_top_cref": {"card_id": "T1", "workspace": str(ws), "status": "voided", "sessionKey": None, "client_ref": "ref-top-cref"},
            "fp_env_cur": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "antigravity:env-cur"},
            "fp_cli_cur": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "antigravity:cli-cur"},
            "fp_unsettled": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "antigravity:unsettled-child"},
            "fp_settled_true": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "antigravity:settled-true"},
        })
        self.set_behavior({
            "sessions": [
                {"sessionKey": "antigravity:human-quote-bound", "workdir": str(ws), "phase": "completed", "preview": "See [dispatch_ref:ref-good]"},
                {"sessionKey": "antigravity:human-quote-unbound", "workdir": str(ws), "phase": "completed", "preview": "See [dispatch_ref:ref-unbound]"},
                {"sessionKey": "antigravity:human-spoof-cref", "workdir": str(ws), "phase": "completed", "clientRef": "ref-good"},
                {"sessionKey": "antigravity:other-child-quote", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord:root", "preview": "[dispatch_ref:ref-good]"},
                {"sessionKey": "antigravity:padded-cref-child", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord:root", "clientRef": " ref-unbound", "preview": "[dispatch_ref:ref-unbound]"},
                {"sessionKey": "antigravity:env-cur", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord:root"},
                {"sessionKey": "antigravity:cli-cur", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord:root"},
                {"sessionKey": "antigravity:unsettled-child", "workdir": str(ws), "phase": "completed", "settled": False, "spawnedFrom": "coord:root"},
                {"sessionKey": "antigravity:settled-true", "workdir": str(ws), "phase": "completed", "settled": True, "spawnedFrom": "coord:root"},
                {"sessionKey": "antigravity:real-child", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord:root"},
                {"sessionKey": "antigravity:spawned-unbound-preview", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord:root", "preview": "[dispatch_ref:ref-unbound]"},
                {"sessionKey": "antigravity:top-explicit-skey", "workdir": str(ws), "phase": "completed"},
                {"sessionKey": "antigravity:top-explicit-cref", "workdir": str(ws), "phase": "completed", "clientRef": "ref-top-cref"},
            ]
        })

        p = self._run_ms_clean_env(
            [
                "--workspace", str(ws), "--apply",
                "--current-session", "antigravity:cli-cur",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ],
            extra_env={"MIRASIM_SESSION_KEY": "antigravity:env-cur"},
        )
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(
            {e["sessionKey"] for e in data["executed"]},
            {
                "antigravity:real-child",
                "antigravity:settled-true",
            },
        )
        prot = {x["sessionKey"]: x["reason"] for x in data["protected"]}
        self.assertEqual(prot["antigravity:human-quote-bound"], "top_level_session")
        self.assertEqual(prot["antigravity:human-quote-unbound"], "top_level_session")
        self.assertEqual(prot["antigravity:human-spoof-cref"], "top_level_session")
        self.assertEqual(prot["antigravity:top-explicit-skey"], "top_level_session")
        self.assertEqual(prot["antigravity:top-explicit-cref"], "top_level_session")
        self.assertEqual(prot["antigravity:spawned-unbound-preview"], "quoted_ref_only")
        self.assertEqual(prot["antigravity:other-child-quote"], "quoted_ref_only")
        self.assertEqual(prot["antigravity:padded-cref-child"], "quoted_ref_only")
        self.assertEqual(prot["antigravity:env-cur"], "current_session")
        self.assertEqual(prot["antigravity:cli-cur"], "current_session")
        self.assertEqual(prot["antigravity:unsettled-child"], "unsettled_session")

    def test_r2_p0_delete_info_and_worktree_fail_closed(self) -> None:
        ws = self.tmp / "ws_r2_ms2"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        (ws / "文档" / "任务卡" / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        keys = [
            "s-rc-fail", "s-non-json", "s-list-json", "s-empty-obj", "s-ok-false",
            "s-err-field", "s-mismatch-skey", "s-mismatch-session-key", "s-mismatch-key", "s-mismatch-id",
            "s-missing-wt", "s-ws-wt", "s-bool-false-wt", "s-int-wt",
            "s-real-wt", "s-list-wt-path", "s-list-wt-bool", "s-list-wt-dict",
            "s-ok-null", "s-ok-empty",
        ]
        self._write_ms_ledgers({
            f"fp_{k}": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": k}
            for k in keys
        })
        sessions = []
        for k in keys:
            item = {"sessionKey": k, "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}
            if k == "s-list-wt-path":
                item["worktreePath"] = "/tmp/real-wt"
            elif k == "s-list-wt-bool":
                item["worktree"] = True
            elif k == "s-list-wt-dict":
                item["worktree"] = {"branch": "feat-x"}
            sessions.append(item)

        self.set_behavior({
            "sessions": sessions,
            "delete_info_by_key": {
                "s-rc-fail": {"rc": 1, "stderr": "boom"},
                "s-non-json": {"rc": 0, "raw_stdout": "not-json\n"},
                "s-list-json": {"rc": 0, "json": []},
                "s-empty-obj": {"rc": 0, "json": {}},
                "s-ok-false": {"rc": 0, "json": {"ok": False, "worktreePath": None}},
                "s-err-field": {"rc": 0, "json": {"error": "not found", "worktreePath": None}},
                "s-mismatch-skey": {"rc": 0, "json": {"sessionKey": "other", "worktreePath": None}},
                "s-mismatch-session-key": {"rc": 0, "json": {"session_key": "other", "worktreePath": None}},
                "s-mismatch-key": {"rc": 0, "json": {"key": "other", "worktreePath": None}},
                "s-mismatch-id": {"rc": 0, "json": {"id": "other", "worktreePath": None}},
                "s-missing-wt": {"rc": 0, "json": {"sessionKey": "s-missing-wt"}},
                "s-ws-wt": {"rc": 0, "json": {"sessionKey": "s-ws-wt", "worktreePath": "   "}},
                "s-bool-false-wt": {"rc": 0, "json": {"sessionKey": "s-bool-false-wt", "worktreePath": False}},
                "s-int-wt": {"rc": 0, "json": {"sessionKey": "s-int-wt", "worktreePath": 0}},
                "s-real-wt": {"rc": 0, "json": {"sessionKey": "s-real-wt", "worktreePath": "/tmp/wt"}},
                "s-list-wt-path": {"rc": 0, "json": {"sessionKey": "s-list-wt-path", "worktreePath": None}},
                "s-list-wt-bool": {"rc": 0, "json": {"sessionKey": "s-list-wt-bool", "worktreePath": ""}},
                "s-list-wt-dict": {"rc": 0, "json": {"sessionKey": "s-list-wt-dict", "worktreePath": None}},
                "s-ok-null": {"rc": 0, "json": {"sessionKey": "s-ok-null", "worktreePath": None}},
                "s-ok-empty": {"rc": 0, "json": {"sessionKey": "s-ok-empty", "worktreePath": ""}},
            },
        })
        p = self._run_ms_clean_env([
            "--workspace", str(ws), "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual({e["sessionKey"] for e in data["executed"]}, {"s-ok-null", "s-ok-empty"})
        prot = {x["sessionKey"]: x["reason"] for x in data["protected"]}
        for k in ("s-rc-fail", "s-non-json", "s-list-json", "s-ok-false", "s-err-field"):
            self.assertEqual(prot[k], "delete_info_failed")
        for k in ("s-mismatch-skey", "s-mismatch-session-key", "s-mismatch-key", "s-mismatch-id"):
            self.assertEqual(prot[k], "delete_info_session_mismatch")
        for k in ("s-empty-obj", "s-missing-wt", "s-ws-wt", "s-bool-false-wt", "s-int-wt"):
            self.assertEqual(prot[k], "delete_info_inconclusive")
        self.assertEqual(prot["s-real-wt"], "has_worktree")
        for k in ("s-list-wt-path", "s-list-wt-bool", "s-list-wt-dict"):
            self.assertEqual(prot[k], "worktree_evidence_conflict")
        for call in self.read_mock_calls():
            self.assertNotIn("--remove-worktree", call["args"])

    def test_r2_p0_card_scope_only_multicard_and_precise_status_parsing(self) -> None:
        ws = self.tmp / "ws_r2_ms3"
        cards_dir = ws / "文档" / "任务卡"
        arch_dir = cards_dir / "_归档"
        arch_dir.mkdir(parents=True)

        (cards_dir / "T1_closed.md").write_text(make_card_text(card_id="T1", status="✅已收口（2026-12-27）"), encoding="utf-8", newline="\n")
        (cards_dir / "T2_review.md").write_text(make_card_text(card_id="T2", status="🟡待复核"), encoding="utf-8", newline="\n")
        (cards_dir / "T3_voided.md").write_text(make_card_text(card_id="T3", status="🗄️作废"), encoding="utf-8", newline="\n")
        (cards_dir / "T4_neg.md").write_text(make_card_text(card_id="T4", status="尚未作废"), encoding="utf-8", newline="\n")
        (cards_dir / "T5_hybrid.md").write_text(make_card_text(card_id="T5", status="✅已收口 / 🟡待复核"), encoding="utf-8", newline="\n")
        (cards_dir / "T6_fenced.md").write_text(
            "# 任务卡 T6\n\n```md\n## 进度回写\n- 状态：✅已收口\n```\n\n<!--\n## 进度回写\n- 状态：🗄️作废\n-->\n\n## 进度回写\n\n- 状态：⏳执行中\n",
            encoding="utf-8",
            newline="\n",
        )
        (cards_dir / "T7_dup_sec.md").write_text(
            make_card_text(card_id="T7", status="✅已收口") + "\n## 进度回写\n\n- 状态：⏳执行中\n",
            encoding="utf-8",
            newline="\n",
        )
        (cards_dir / "T8_indented.md").write_text(
            "# 任务卡 T8\n\n## 进度回写\n\n  - 状态：✅已收口\n",
            encoding="utf-8",
            newline="\n",
        )
        (arch_dir / "T9_arch.md").write_text(make_card_text(card_id="T9", status="✅已收口"), encoding="utf-8", newline="\n")

        self._write_ms_ledgers({
            "fp_t2_active": {"card_id": "T2", "workspace": str(ws), "status": "success", "sessionKey": "s-t2-active"},
            "fp_both_t1": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "s-both-t1-t2"},
            "fp_both_t2": {"card_id": "T2", "workspace": str(ws), "status": "success", "sessionKey": "s-both-t1-t2"},
            "fp_both_ok1": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "s-both-closed"},
            "fp_both_ok2": {"card_id": "T3", "workspace": str(ws), "status": "success", "sessionKey": "s-both-closed"},
            "fp_t4": {"card_id": "T4", "workspace": str(ws), "status": "success", "sessionKey": "s-t4-neg"},
            "fp_t5": {"card_id": "T5", "workspace": str(ws), "status": "success", "sessionKey": "s-t5-hybrid"},
            "fp_t6": {"card_id": "T6", "workspace": str(ws), "status": "success", "sessionKey": "s-t6-fenced"},
            "fp_t7": {"card_id": "T7", "workspace": str(ws), "status": "success", "sessionKey": "s-t7-dup-sec"},
            "fp_t8": {"card_id": "T8", "workspace": str(ws), "status": "success", "sessionKey": "s-t8-indented"},
            "fp_t9": {"card_id": "T9", "workspace": str(ws), "status": "success", "sessionKey": "s-t9-arch"},
        })
        all_keys = [
            "s-t2-active", "s-both-t1-t2", "s-both-closed", "s-t4-neg",
            "s-t5-hybrid", "s-t6-fenced", "s-t7-dup-sec", "s-t8-indented", "s-t9-arch",
        ]
        self.set_behavior({
            "sessions": [
                {"sessionKey": k, "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}
                for k in all_keys
            ]
        })

        # Explicit --card T2 on open T2 MUST protect active sessions
        p_t2 = self._run_ms_clean_env([
            "--workspace", str(ws), "--card", "T2", "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_t2.returncode, 0, msg=p_t2.stdout + p_t2.stderr)
        d_t2 = json.loads(p_t2.stdout)
        self.assertEqual(d_t2["executed"], [])
        prot_t2 = {x["sessionKey"]: x["reason"] for x in d_t2["protected"]}
        self.assertEqual(prot_t2["s-t2-active"], "open_card_active_session")
        self.assertEqual(prot_t2["s-both-t1-t2"], "open_card_active_session")

        # Multi-card session (closed T1 + open T2) MUST STILL be protected even with --card T1
        p_t1 = self._run_ms_clean_env([
            "--workspace", str(ws), "--card", "T1", "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_t1.returncode, 0, msg=p_t1.stdout + p_t1.stderr)
        d_t1 = json.loads(p_t1.stdout)
        self.assertEqual({e["sessionKey"] for e in d_t1["executed"]}, {"s-both-closed"})
        prot_t1 = {x["sessionKey"]: x["reason"] for x in d_t1["protected"]}
        self.assertEqual(prot_t1["s-both-t1-t2"], "open_card_active_session")
        self.assertEqual(prot_t1["s-t2-active"], "card_filter_mismatch")

        # Default scan blocks negated/hybrid/fenced/duplicate-section/indented cards & allows archived closed T9
        p_all = self._run_ms_clean_env([
            "--workspace", str(ws),
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        d_all = json.loads(p_all.stdout)
        self.assertEqual({c["sessionKey"] for c in d_all["candidates"]}, {"s-both-closed", "s-t9-arch"})
        prot_all = {x["sessionKey"]: x["reason"] for x in d_all["protected"]}
        for k in ("s-t2-active", "s-both-t1-t2", "s-t4-neg", "s-t5-hybrid", "s-t6-fenced", "s-t7-dup-sec", "s-t8-indented"):
            self.assertEqual(prot_all[k], "open_card_active_session", msg=f"Failed for {k}")

    def test_r2_p0_empty_workspace_early_errors_and_malformed_entries_audit_json(self) -> None:
        ws = self.tmp / "ws_r2_ms4"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        (ws / "文档" / "任务卡" / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )

        # All early errors must emit valid structured audit JSON (ok=false, 0 mock CLI calls)
        early_cases = [
            ["--workspace", "", "--apply", "--mirasim-bin", str(self.mock_cli)],
            ["--workspace", "   ", "--apply", "--mirasim-bin", str(self.mock_cli)],
            ["--workspace", str(self.tmp / "nonexistent_ws"), "--mirasim-bin", str(self.mock_cli)],
            ["--workspace", str(ws), "--action", "archive", "--purge-native", "--mirasim-bin", str(self.mock_cli)],
            ["--workspace", str(ws), "--unknown-flag", "--mirasim-bin", str(self.mock_cli)],
            ["--apply"],
            ["--workspace", str(ws), "--mirasim-bin", str(self.tmp / "missing_mirasim_cli")],
            ["--workspace", str(ws), "--port", "0", "--mirasim-bin", str(self.mock_cli)],
        ]
        for argv in early_cases:
            p_err = self._run_ms_clean_env(argv)
            self.assertNotEqual(p_err.returncode, 0, msg=f"Expected non-zero rc for {argv}")
            out = json.loads(p_err.stdout)
            self.assertFalse(out["ok"])
            self.assertEqual(out["candidates"], [])
            self.assertEqual(out["executed"], [])
            self.assertEqual(out["protected"], [])
            self.assertGreaterEqual(len(out["errors"]), 1)
            self.assertEqual(out["summary"]["errors"], len(out["errors"]))
        self.assertEqual(self.read_mock_calls(), [])

        # Malformed & duplicate session entries recorded in protected while preserving spawnedFrom parent protection
        self._write_ms_ledgers({
            "fp_ok": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "s-valid"},
            "fp_dup": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "s-dup"},
            "fp_par": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "s-malformed-parent"},
        })
        self.set_behavior({
            "sessions": [
                "not-a-dict",
                12345,
                {"workdir": str(ws), "phase": "completed", "spawnedFrom": "s-malformed-parent"},
                {"sessionKey": "   ", "workdir": str(ws), "phase": "completed"},
                {"sessionKey": "s-malformed-parent", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "s-dup", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "s-dup", "workdir": str(ws), "phase": "streaming", "running": True, "spawnedFrom": "coord"},
                {"sessionKey": "s-valid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
            ]
        })
        p_mal = self._run_ms_clean_env([
            "--workspace", str(ws), "--apply",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_mal.returncode, 0, msg=p_mal.stdout + p_mal.stderr)
        dm = json.loads(p_mal.stdout)
        self.assertEqual(dm["summary"]["scanned"], 8)
        self.assertEqual(dm["summary"]["candidates"] + dm["summary"]["protected"], 8)
        self.assertEqual({e["sessionKey"] for e in dm["executed"]}, {"s-valid"})
        mal_reasons = [x for x in dm["protected"] if x["reason"] == "malformed_session_entry"]
        self.assertEqual(len(mal_reasons), 6)
        par_entries = [x for x in dm["protected"] if x["sessionKey"] == "s-malformed-parent"]
        self.assertEqual(len(par_entries), 1)
        self.assertEqual(par_entries[0]["reason"], "is_parent_session")

    def test_r2_supplement_type1_raw_html_block_status_spoof_blocked(self) -> None:
        ws = self.tmp / "ws_r2_ms_html"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)

        # Open cards preceded by CommonMark type-1 raw HTML blocks spoofing `✅已收口`
        for idx, tag in enumerate(("script", "style", "pre", "textarea"), start=1):
            cid = f"TH{idx}"
            (cards_dir / f"{cid}_open_{tag}.md").write_text(
                f"# {cid} open with {tag}\n"
                f"<{tag}>\n"
                "## 进度回写\n"
                "- 状态：✅已收口\n"
                f"</{tag}>\n\n"
                "## 进度回写\n"
                "- 状态：⏳执行中\n"
                "- 执行方：进行中\n",
                encoding="utf-8",
                newline="\n",
            )

        # Positive control: legitimately closed card with a <pre> block containing an open status example
        (cards_dir / "TH5_closed_with_pre.md").write_text(
            "# TH5 closed\n"
            "<pre>\n"
            "## 进度回写\n"
            "- 状态：⏳执行中\n"
            "</pre>\n\n"
            "## 进度回写\n"
            "- 状态：✅已收口\n"
            "- 执行方：已完成\n",
            encoding="utf-8",
            newline="\n",
        )

        self._write_ms_ledgers({
            f"fp_th{i}": {"card_id": f"TH{i}", "workspace": str(ws), "status": "success", "sessionKey": f"s-th{i}"}
            for i in range(1, 6)
        })
        self.set_behavior({
            "sessions": [
                {"sessionKey": f"s-th{i}", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}
                for i in range(1, 6)
            ]
        })

        p = self._run_ms_clean_env([
            "--workspace", str(ws), "--apply",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        d = json.loads(p.stdout)
        self.assertEqual({e["sessionKey"] for e in d["executed"]}, {"s-th5"})
        prot = {x["sessionKey"]: x["reason"] for x in d["protected"]}
        for i in range(1, 5):
            self.assertEqual(prot[f"s-th{i}"], "open_card_active_session", msg=f"TH{i} spoof not blocked")

    def test_r3_p0_corrupted_ledgers_and_blank_card_filter_fail_closed(self) -> None:
        ws = self.tmp / "ws_r3_corrupt"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)
        (cards_dir / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        (cards_dir / "T2_open.md").write_text(
            make_card_text(card_id="T2", status="⏳执行中"), encoding="utf-8", newline="\n"
        )
        self.set_behavior({
            "sessions": [
                {"sessionKey": "s-both", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
            ]
        })

        # 1. Truncated review ledger (`{"triggered":`) when dispatch ledger points to closed T1 -> MUST fail closed with 0 host calls
        disp_path = self.state_dir / "executor-dispatcher-state.json"
        rev_path = self.state_dir / "review-dispatcher-state.json"
        disp_valid = json.dumps({
            "version": 1,
            "records": {"fp1": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "s-both"}},
        }, ensure_ascii=False)
        disp_path.write_text(disp_valid, encoding="utf-8", newline="\n")

        corrupt_review_payloads = [
            '{"triggered":',
            "[]",
            '{"version": 1}',
            '{"triggered": "not-a-dict"}',
            '{"triggered": {"fp_bad": "not-an-object"}}',
            '{"triggered": {"fp_bad_hist": {"card_id": "T2", "workspace": "x", "history": ["bad"]}}}',
        ]
        for idx, raw_rev in enumerate(corrupt_review_payloads):
            rev_path.write_text(raw_rev, encoding="utf-8", newline="\n")
            p = self._run_ms_clean_env([
                "--workspace", str(ws), "--card", "T1", "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p.returncode, 1, msg=f"Corrupt review #{idx} must return rc=1: {p.stdout}")
            out = json.loads(p.stdout)
            self.assertFalse(out["ok"])
            self.assertEqual(out["executed"], [])
            self.assertEqual(out["candidates"], [])
            self.assertTrue(any(e.get("reason") == "ledger_corrupted" for e in out["errors"]), msg=str(out))
            self.assertEqual(self.read_mock_calls(), [], msg=f"Corrupt review #{idx} must make 0 host calls")
            self.assertEqual(disp_path.read_text(encoding="utf-8"), disp_valid)
            self.assertEqual(rev_path.read_text(encoding="utf-8"), raw_rev)

        # 2. Invalid dispatch ledger structures -> fail closed with 0 host calls
        rev_valid = json.dumps({"triggered": {}}, ensure_ascii=False)
        rev_path.write_text(rev_valid, encoding="utf-8", newline="\n")
        for idx, raw_disp in enumerate((
            '{"records":',
            "[]",
            '{"version": 1}',
            '{"records": 123}',
            '{"records": {"fp1": ["bad"]}}',
            '{"records": {"fp1": {"card_id": "T1", "history": "bad"}}}',
        )):
            disp_path.write_text(raw_disp, encoding="utf-8", newline="\n")
            p = self._run_ms_clean_env([
                "--workspace", str(ws), "--apply",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p.returncode, 1, msg=f"Corrupt dispatch #{idx} must return rc=1")
            out = json.loads(p.stdout)
            self.assertFalse(out["ok"])
            self.assertEqual(out["executed"], [])
            self.assertTrue(any(e.get("reason") == "ledger_corrupted" for e in out["errors"]), msg=str(out))
            self.assertEqual(self.read_mock_calls(), [])

        # 3. Explicit blank --card variants -> fail closed (invalid_card_filter, 0 host calls)
        disp_path.write_text(disp_valid, encoding="utf-8", newline="\n")
        for bad_card_args in (
            ["--card", ", "],
            ["--card", ""],
            ["--card", "   "],
            ["--card", ",,,"],
            ["--card", "T1", "--card", " , "],
        ):
            p = self._run_ms_clean_env([
                "--workspace", str(ws), *bad_card_args, "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p.returncode, 2, msg=f"Blank {bad_card_args} should fail with rc=2: {p.stdout}")
            out = json.loads(p.stdout)
            self.assertFalse(out["ok"])
            self.assertEqual(out["executed"], [])
            self.assertTrue(any(e.get("reason") == "invalid_card_filter" for e in out["errors"]), msg=str(out))
            self.assertEqual(self.read_mock_calls(), [])

    def test_r3_p0_strict_top_level_unconfirmable_obsolete_and_quoted_ref_only(self) -> None:
        ws = self.tmp / "ws_r3_item3"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)
        (cards_dir / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        (cards_dir / "T2_open.md").write_text(
            make_card_text(card_id="T2", status="⏳执行中"), encoding="utf-8", newline="\n"
        )
        (cards_dir / "T3_broken.md").write_text(
            "# 任务卡 T3\n\n## 无进度节\n\n- 状态：✅已收口\n", encoding="utf-8", newline="\n"
        )
        # Duplicate card files for T4 -> unparseable/ambiguous
        (cards_dir / "T4_a.md").write_text(
            make_card_text(card_id="T4", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        (cards_dir / "T4_b.md").write_text(
            make_card_text(card_id="T4", status="✅已收口"), encoding="utf-8", newline="\n"
        )

        self._write_ms_ledgers(
            disp_records={
                "fp_top_sk": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "s-top-skey"},
                "fp_top_cr": {"card_id": "T1", "workspace": str(ws), "status": "voided", "sessionKey": None, "client_ref": "cref-top"},
                "fp_void_nocard": {"workspace": str(ws), "status": "voided", "sessionKey": "s-void-nocard"},
                "fp_fail_missing": {"card_id": "T99", "workspace": str(ws), "status": "failure", "sessionKey": "s-fail-missing"},
                "fp_sup_broken": {"card_id": "T3", "workspace": str(ws), "status": "superseded", "sessionKey": "s-sup-broken"},
                "fp_void_dup": {"card_id": "T4", "workspace": str(ws), "status": "voided", "sessionKey": "s-void-dup"},
                "fp_obsolete_open_ok": {"card_id": "T2", "workspace": str(ws), "status": "voided", "sessionKey": "s-void-open-ok"},
                "fp_fail_open_ok": {"card_id": "T2", "workspace": str(ws), "status": "failure", "sessionKey": "s-fail-open-ok"},
                "fp_hist_open_ok": {
                    "card_id": "T2",
                    "workspace": str(ws),
                    "status": "success",
                    "sessionKey": "s-live-t2",
                    "history": [{"card_id": "T2", "status": "superseded", "sessionKey": "s-hist-open-ok"}],
                },
                "fp_unbound_disp": {"card_id": "T1", "workspace": str(ws), "status": "voided", "sessionKey": None, "client_ref": "disp-ref-unbound"},
            },
            rev_records={
                "fp_unbound_rev": {"card_id": "T1", "workspace": str(ws), "status": "voided", "sessionKey": None, "client_ref": "rev-ref-unbound"},
            },
        )
        self.set_behavior({
            "sessions": [
                {"sessionKey": "s-top-skey", "workdir": str(ws), "phase": "completed"},
                {"sessionKey": "s-top-cref", "workdir": str(ws), "phase": "completed", "clientRef": "cref-top"},
                {"sessionKey": "s-void-nocard", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "s-fail-missing", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "s-sup-broken", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "s-void-dup", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "s-void-open-ok", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "s-fail-open-ok", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "s-hist-open-ok", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "s-live-t2", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "s-quote-rev", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord", "preview": "Notes about [review_ref:rev-ref-unbound]"},
                {"sessionKey": "s-quote-disp", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord", "title": "Inspect [dispatch_ref:disp-ref-unbound]"},
            ]
        })

        p = self._run_ms_clean_env([
            "--workspace", str(ws), "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        d = json.loads(p.stdout)

        # Positive control: obsolete records on validly parsed open card T2 ARE eligible & deleted
        self.assertEqual(
            {e["sessionKey"] for e in d["executed"]},
            {"s-void-open-ok", "s-fail-open-ok", "s-hist-open-ok"},
        )
        prot = {x["sessionKey"]: x["reason"] for x in d["protected"]}
        self.assertEqual(prot["s-top-skey"], "top_level_session")
        self.assertEqual(prot["s-top-cref"], "top_level_session")
        self.assertEqual(prot["s-void-nocard"], "unconfirmable_card_status")
        self.assertEqual(prot["s-fail-missing"], "unconfirmable_card_status")
        self.assertEqual(prot["s-sup-broken"], "unconfirmable_card_status")
        self.assertEqual(prot["s-void-dup"], "unconfirmable_card_status")
        self.assertEqual(prot["s-live-t2"], "open_card_active_session")
        self.assertEqual(prot["s-quote-rev"], "quoted_ref_only")
        self.assertEqual(prot["s-quote-disp"], "quoted_ref_only")

        # Verify 0 delete calls were issued for any protected session
        deleted_keys = [
            c["args"][c["args"].index("--session") + 1]
            for c in self.read_mock_calls()
            if "delete" in c["args"] and "--session" in c["args"]
        ]
        self.assertEqual(set(deleted_keys), {"s-void-open-ok", "s-fail-open-ok", "s-hist-open-ok"})

    def test_r3_p1_host_receipt_audit_rc0_failures_and_unconfirmed(self) -> None:
        ws = self.tmp / "ws_r3_receipt"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        (ws / "文档" / "任务卡" / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        del_keys = [
            "s-ok-false",
            "s-ok-true-err",
            "s-deleted-false",
            "s-success-false",
            "s-non-json",
            "s-list-json",
        ]
        self._write_ms_ledgers({
            f"fp_{k}": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": k}
            for k in del_keys
        })
        self.set_behavior({
            "sessions": [
                {"sessionKey": k, "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}
                for k in del_keys
            ],
            "delete_by_key": {
                "s-ok-false": {"rc": 0, "json": {"ok": False, "error": "denied"}},
                "s-ok-true-err": {"rc": 0, "json": {"ok": True, "error": "denied"}},
                "s-deleted-false": {"rc": 0, "json": {"ok": True, "deleted": False}},
                "s-success-false": {"rc": 0, "json": {"success": False}},
                "s-non-json": {"rc": 0, "raw_stdout": "not-json-receipt\n"},
                "s-list-json": {"rc": 0, "json": ["unexpected-list"]},
            },
            "archive_by_key": {
                "s-ok-false": {"rc": 0, "json": {"ok": False, "error": "denied"}},
                "s-ok-true-err": {"rc": 0, "json": {"ok": True, "error": "denied"}},
                "s-deleted-false": {"rc": 0, "json": {"ok": True, "archived": False}},
                "s-success-false": {"rc": 0, "json": {"success": False}},
                "s-non-json": {"rc": 0, "raw_stdout": "plain-text-error\n"},
                "s-list-json": {"rc": 0, "json": []},
            },
        })

        for action, extra in (("delete", ["--purge-native"]), ("archive", [])):
            p = self._run_ms_clean_env([
                "--workspace", str(ws), "--action", action, "--apply", *extra,
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p.returncode, 1, msg=f"{action} rc=0 failed receipts must exit rc=1: {p.stdout}")
            d = json.loads(p.stdout)
            self.assertFalse(d["ok"])
            self.assertEqual(d["executed"], [])
            self.assertEqual(d["summary"]["executed"], 0)
            self.assertEqual(d["summary"]["errors"], len(del_keys))
            err_by_key = {e["sessionKey"]: e["reason"] for e in d["errors"]}
            self.assertEqual(err_by_key["s-ok-false"], "host_action_failed")
            self.assertEqual(err_by_key["s-ok-true-err"], "host_action_failed")
            self.assertEqual(err_by_key["s-deleted-false"], "host_action_failed")
            self.assertEqual(err_by_key["s-success-false"], "host_action_failed")
            self.assertEqual(err_by_key["s-non-json"], "host_action_unconfirmed")
            self.assertEqual(err_by_key["s-list-json"], "host_action_unconfirmed")

        # Positive control: clean archive & delete receipts return ok=True, rc=0
        self.set_behavior({
            "sessions": [
                {"sessionKey": "s-ok-false", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}
            ],
        })
        p_good = self._run_ms_clean_env([
            "--workspace", str(ws), "--action", "archive", "--apply",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_good.returncode, 0, msg=p_good.stdout + p_good.stderr)
        dg = json.loads(p_good.stdout)
        self.assertTrue(dg["ok"])
        self.assertEqual([e["sessionKey"] for e in dg["executed"]], ["s-ok-false"])
        self.assertEqual(dg["errors"], [])

    def test_r4_p0_multicontainer_and_malformed_ledger_fields_fail_closed(self) -> None:
        ws = self.tmp / "ws_r4_multicontainer"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)
        (cards_dir / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        (cards_dir / "T2_open.md").write_text(
            make_card_text(card_id="T2", status="⏳执行中"), encoding="utf-8", newline="\n"
        )
        disp_path = self.state_dir / "executor-dispatcher-state.json"
        rev_path = self.state_dir / "review-dispatcher-state.json"

        self.set_behavior({
            "sessions": [
                {"sessionKey": "kid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
            ]
        })

        # 1. Dual-container review ledger {"triggered": {}, "records": {"x": <active T2>}} MUST protect kid even with --card T1 --apply --purge-native
        disp_valid = {
            "version": 1,
            "records": {
                "fp_t1": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
            },
        }
        disp_path.write_text(json.dumps(disp_valid, ensure_ascii=False), encoding="utf-8", newline="\n")
        rev_path.write_text(json.dumps({
            "triggered": {},
            "records": {
                "x": {"card": "T2", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
            },
        }, ensure_ascii=False), encoding="utf-8", newline="\n")

        p_dual = self._run_ms_clean_env([
            "--workspace", str(ws), "--card", "T1", "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_dual.returncode, 0, msg=p_dual.stdout + p_dual.stderr)
        d_dual = json.loads(p_dual.stdout)
        self.assertTrue(d_dual["ok"])
        self.assertEqual(d_dual["executed"], [])
        prot_dual = {x["sessionKey"]: x["reason"] for x in d_dual["protected"]}
        self.assertEqual(prot_dual.get("kid"), "open_card_active_session")
        del_calls_dual = [c for c in self.read_mock_calls() if "delete" in c["args"]]
        self.assertEqual(del_calls_dual, [], msg="Dual-container active T2 must prevent host delete")

        # 2. Malformed 2nd container {"triggered": {}, "records": 5} (and dispatch {"records": {}, "dispatches": 5}) -> ledger_corrupted, rc=1, ok=False, 0 host calls
        if self.log_file.exists():
            self.log_file.unlink()
        rev_path.write_text(json.dumps({"triggered": {}, "records": 5}), encoding="utf-8", newline="\n")
        p_bad_c2 = self._run_ms_clean_env([
            "--workspace", str(ws), "--card", "T1", "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_bad_c2.returncode, 1, msg=p_bad_c2.stdout)
        d_c2 = json.loads(p_bad_c2.stdout)
        self.assertFalse(d_c2["ok"])
        self.assertEqual(d_c2["executed"], [])
        self.assertTrue(any(e.get("reason") == "ledger_corrupted" for e in d_c2["errors"]), msg=str(d_c2))
        self.assertEqual(self.read_mock_calls(), [])

        rev_path.write_text(json.dumps({"triggered": {}}), encoding="utf-8", newline="\n")
        disp_path.write_text(json.dumps({"records": {}, "dispatches": 5}), encoding="utf-8", newline="\n")
        p_bad_d2 = self._run_ms_clean_env([
            "--workspace", str(ws), "--card", "T1", "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_bad_d2.returncode, 1, msg=p_bad_d2.stdout)
        d_d2 = json.loads(p_bad_d2.stdout)
        self.assertFalse(d_d2["ok"])
        self.assertEqual(d_d2["executed"], [])
        self.assertTrue(any(e.get("reason") == "ledger_corrupted" for e in d_d2["errors"]), msg=str(d_d2))
        self.assertEqual(self.read_mock_calls(), [])

        # 3. Malformed field types (pre-workspace-filter validation) -> ledger_corrupted, rc=1, ok=False, 0 host calls
        disp_path.write_text(json.dumps(disp_valid, ensure_ascii=False), encoding="utf-8", newline="\n")
        malformed_rev_records = [
            ("workspace_list", {"card": "T2", "workspace": ["/ws"], "status": "success", "sessionKey": "kid"}),
            ("sessionKey_list", {"card": "T2", "workspace": str(ws), "status": "success", "sessionKey": ["kid"]}),
            ("client_ref_list", {"card": "T2", "workspace": str(ws), "status": "success", "sessionKey": "kid", "client_ref": [123]}),
            ("history_sessionKey_list", {
                "card": "T2", "workspace": "/other-unrelated-ws", "status": "success", "sessionKey": "other",
                "history": [{"card": "T2", "status": "voided", "sessionKey": ["kid"]}],
            }),
            ("history_workspace_int", {
                "card": "T2", "workspace": "/other-unrelated-ws", "status": "success", "sessionKey": "other",
                "history": [{"card": "T2", "status": "voided", "sessionKey": "kid", "workspace": 42}],
            }),
        ]
        for label, bad_rec in malformed_rev_records:
            if self.log_file.exists():
                self.log_file.unlink()
            rev_path.write_text(json.dumps({"triggered": {"fp_bad": bad_rec}}, ensure_ascii=False), encoding="utf-8", newline="\n")
            p_m = self._run_ms_clean_env([
                "--workspace", str(ws), "--card", "T1", "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p_m.returncode, 1, msg=f"Malformed {label} must return rc=1: {p_m.stdout}")
            dm = json.loads(p_m.stdout)
            self.assertFalse(dm["ok"], msg=f"Malformed {label} must set ok=False")
            self.assertEqual(dm["executed"], [], msg=f"Malformed {label} must execute 0 actions")
            self.assertTrue(any(e.get("reason") == "ledger_corrupted" for e in dm["errors"]), msg=f"{label}: {dm}")
            self.assertEqual(self.read_mock_calls(), [], msg=f"Malformed {label} must make 0 host calls")

    def test_r4_p0_history_missing_card_id_no_parent_inheritance(self) -> None:
        ws = self.tmp / "ws_r4_history_nocard"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)
        (cards_dir / "T2_open.md").write_text(
            make_card_text(card_id="T2", status="⏳执行中"), encoding="utf-8", newline="\n"
        )
        self._write_ms_ledgers({
            "fp_t2": {
                "card_id": "T2",
                "workspace": str(ws),
                "status": "success",
                "sessionKey": "other",
                "history": [{"sessionKey": "kid", "status": "voided"}],
            }
        })
        self.set_behavior({
            "sessions": [
                {"sessionKey": "other", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "kid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
            ]
        })

        # Default scan: kid stays card_id=None -> protected with unconfirmable_card_status, 0 host delete calls
        p = self._run_ms_clean_env([
            "--workspace", str(ws), "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
        d = json.loads(p.stdout)
        self.assertTrue(d["ok"])
        self.assertEqual(d["executed"], [])
        prot_by_key = {x["sessionKey"]: x for x in d["protected"]}
        self.assertEqual(prot_by_key["kid"]["reason"], "unconfirmable_card_status")
        self.assertIsNone(prot_by_key["kid"]["card"])
        self.assertEqual(prot_by_key["other"]["reason"], "open_card_active_session")
        del_calls = [c for c in self.read_mock_calls() if "delete" in c["args"]]
        self.assertEqual(del_calls, [], msg="Cardless history entry must never be deleted")

        # Explicit --card T2 scan: kid is NOT inherited as T2 -> 0 host delete calls
        if self.log_file.exists():
            self.log_file.unlink()
        p_c2 = self._run_ms_clean_env([
            "--workspace", str(ws), "--card", "T2", "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_c2.returncode, 0, msg=p_c2.stdout + p_c2.stderr)
        d_c2 = json.loads(p_c2.stdout)
        self.assertEqual(d_c2["executed"], [])
        del_calls_c2 = [c for c in self.read_mock_calls() if "delete" in c["args"]]
        self.assertEqual(del_calls_c2, [])

        # Positive control: history item with explicit card_id="T2" IS eligible & deleted
        self._write_ms_ledgers({
            "fp_t2": {
                "card_id": "T2",
                "workspace": str(ws),
                "status": "success",
                "sessionKey": "other",
                "history": [{"card_id": "T2", "sessionKey": "kid", "status": "voided"}],
            }
        })
        p_ok = self._run_ms_clean_env([
            "--workspace", str(ws), "--card", "T2", "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_ok.returncode, 0, msg=p_ok.stdout + p_ok.stderr)
        d_ok = json.loads(p_ok.stdout)
        self.assertEqual([e["sessionKey"] for e in d_ok["executed"]], ["kid"])

    def test_r4_p1_host_delete_archive_explicit_positive_confirmation_receipt(self) -> None:
        ws = self.tmp / "ws_r4_receipt_confirm"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        (ws / "文档" / "任务卡" / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        self._write_ms_ledgers({
            "fp_kid": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
        })

        # Unconfirmed receipts (empty stdout, {}, wrong sessionKey/session_key/key/id) MUST fail with host_action_unconfirmed for BOTH delete and archive
        unconfirmed_specs = [
            ("empty_stdout", {"rc": 0, "raw_stdout": ""}),
            ("empty_object", {"rc": 0, "json": {}}),
            ("wrong_sessionKey", {"rc": 0, "json": {"ok": True, "sessionKey": "wrong-key"}}),
            ("wrong_session_key", {"rc": 0, "json": {"ok": True, "session_key": "wrong-key"}}),
            ("wrong_key_deleted_true", {"rc": 0, "json": {"ok": True, "deleted": True, "key": "wrong"}}),
            ("wrong_key_archived_true", {"rc": 0, "json": {"ok": True, "archived": True, "key": "wrong"}}),
            ("wrong_id", {"rc": 0, "json": {"ok": True, "id": "wrong-key"}}),
        ]
        for action, extra_flags, key_map_field in (
            ("delete", ["--purge-native"], "delete_by_key"),
            ("archive", [], "archive_by_key"),
        ):
            for label, spec in unconfirmed_specs:
                self.set_behavior({
                    "sessions": [{"sessionKey": "kid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}],
                    key_map_field: {"kid": spec},
                })
                p = self._run_ms_clean_env([
                    "--workspace", str(ws), "--action", action, "--apply", *extra_flags,
                    "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
                ])
                self.assertEqual(p.returncode, 1, msg=f"{action} {label} must return rc=1: {p.stdout}")
                d = json.loads(p.stdout)
                self.assertFalse(d["ok"], msg=f"{action} {label} must set ok=False")
                self.assertEqual(d["executed"], [], msg=f"{action} {label} must have empty executed[]")
                self.assertEqual(len(d["errors"]), 1, msg=f"{action} {label}: {d}")
                self.assertEqual(d["errors"][0]["reason"], "host_action_unconfirmed", msg=f"{action} {label}: {d}")

        # Explicit positive confirmation receipts -> executed==1, errors==[], ok=True, rc=0
        for action, extra_flags, key_map_field, receipt in (
            ("delete", ["--purge-native"], "delete_by_key", {"ok": True, "deleted": True, "sessionKey": "kid"}),
            ("archive", [], "archive_by_key", {"archived": True, "sessionKey": "kid"}),
        ):
            self.set_behavior({
                "sessions": [{"sessionKey": "kid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}],
                key_map_field: {"kid": {"rc": 0, "json": receipt}},
            })
            p_pos = self._run_ms_clean_env([
                "--workspace", str(ws), "--action", action, "--apply", *extra_flags,
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p_pos.returncode, 0, msg=f"{action} positive receipt failed: {p_pos.stdout}\n{p_pos.stderr}")
            dp = json.loads(p_pos.stdout)
            self.assertTrue(dp["ok"])
            self.assertEqual(len(dp["executed"]), 1)
            self.assertEqual(dp["executed"][0]["sessionKey"], "kid")
            self.assertEqual(dp["errors"], [])

    def test_r5_dict_only_ledger_containers_and_dual_container_protection(self) -> None:
        ws = self.tmp / "ws_r5_dict_ledgers"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)
        (cards_dir / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        (cards_dir / "T2_open.md").write_text(
            make_card_text(card_id="T2", status="⏳执行中"), encoding="utf-8", newline="\n"
        )
        disp_path = self.state_dir / "executor-dispatcher-state.json"
        rev_path = self.state_dir / "review-dispatcher-state.json"

        self.set_behavior({
            "sessions": [
                {"sessionKey": "kid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
            ]
        })

        valid_disp = {
            "version": 1,
            "records": {
                "fp_t1": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
            },
        }
        valid_rev = {"version": 1, "triggered": {}}

        # 1. Review ledger list containers (empty list AND non-empty list) -> ledger_corrupted, rc=1, ok=False, 0 host calls
        rev_list_cases = [
            ("rev_records_empty_list", {"triggered": {}, "records": []}),
            (
                "rev_records_nonempty_list",
                {
                    "triggered": {},
                    "records": [{"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "probe"}],
                },
            ),
        ]
        for label, bad_rev in rev_list_cases:
            if self.log_file.exists():
                self.log_file.unlink()
            disp_path.write_text(json.dumps(valid_disp, ensure_ascii=False), encoding="utf-8", newline="\n")
            rev_path.write_text(json.dumps(bad_rev, ensure_ascii=False), encoding="utf-8", newline="\n")
            p = self._run_ms_clean_env([
                "--workspace", str(ws), "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p.returncode, 1, msg=f"{label} must exit 1: {p.stdout}")
            d = json.loads(p.stdout)
            self.assertFalse(d["ok"], msg=f"{label} must set ok=False")
            self.assertEqual(d["executed"], [], msg=f"{label} must execute 0 actions")
            self.assertTrue(any(e.get("reason") == "ledger_corrupted" for e in d["errors"]), msg=f"{label}: {d}")
            self.assertEqual(self.read_mock_calls(), [], msg=f"{label} must make 0 host calls")

        # 2. Dispatch ledger list containers -> ledger_corrupted, rc=1, ok=False, 0 host calls
        disp_list_cases = [
            ("disp_dispatches_empty_list", {"records": {}, "dispatches": []}),
            ("disp_records_empty_list", {"records": [], "dispatches": {}}),
            (
                "disp_records_nonempty_list",
                {"records": [{"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "kid"}]},
            ),
        ]
        for label, bad_disp in disp_list_cases:
            if self.log_file.exists():
                self.log_file.unlink()
            disp_path.write_text(json.dumps(bad_disp, ensure_ascii=False), encoding="utf-8", newline="\n")
            rev_path.write_text(json.dumps(valid_rev, ensure_ascii=False), encoding="utf-8", newline="\n")
            p = self._run_ms_clean_env([
                "--workspace", str(ws), "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p.returncode, 1, msg=f"{label} must exit 1: {p.stdout}")
            d = json.loads(p.stdout)
            self.assertFalse(d["ok"], msg=f"{label} must set ok=False")
            self.assertEqual(d["executed"], [], msg=f"{label} must execute 0 actions")
            self.assertTrue(any(e.get("reason") == "ledger_corrupted" for e in d["errors"]), msg=f"{label}: {d}")
            self.assertEqual(self.read_mock_calls(), [], msg=f"{label} must make 0 host calls")

        # 3. Dual-container dict merge protection control:
        #    same sessionKey in both dispatch records (closed T1) and dispatches (open T2) -> protected, 0 delete calls
        if self.log_file.exists():
            self.log_file.unlink()
        disp_path.write_text(json.dumps({
            "version": 1,
            "records": {
                "fp_t1": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
            },
            "dispatches": {
                "fp_t2": {"card_id": "T2", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
            },
        }, ensure_ascii=False), encoding="utf-8", newline="\n")
        rev_path.write_text(json.dumps(valid_rev, ensure_ascii=False), encoding="utf-8", newline="\n")
        p_merge = self._run_ms_clean_env([
            "--workspace", str(ws), "--card", "T1", "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_merge.returncode, 0, msg=p_merge.stdout + p_merge.stderr)
        d_merge = json.loads(p_merge.stdout)
        self.assertTrue(d_merge["ok"])
        self.assertEqual(d_merge["executed"], [])
        prot_merge = {x["sessionKey"]: x["reason"] for x in d_merge["protected"]}
        self.assertEqual(prot_merge.get("kid"), "open_card_active_session")
        del_calls = [c for c in self.read_mock_calls() if "delete" in c["args"]]
        self.assertEqual(del_calls, [], msg="Dual-container dispatch dict merge must protect open T2")

    def test_r5_strict_stdout_json_and_explicit_null_identity_key_rejection(self) -> None:
        ws = self.tmp / "ws_r5_strict_json_id"
        (ws / "文档" / "任务卡").mkdir(parents=True)
        (ws / "文档" / "任务卡" / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        self._write_ms_ledgers({
            "fp_kid": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
        })

        # 1. delete-info with non-JSON prefix -> delete_info_failed, 0 delete calls
        if self.log_file.exists():
            self.log_file.unlink()
        self.set_behavior({
            "sessions": [{"sessionKey": "kid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}],
            "delete_info_by_key": {
                "kid": {"rc": 0, "raw_stdout": 'error: {"worktreePath": null, "sessionKey": "kid"}\n'},
            },
        })
        p_di_pref = self._run_ms_clean_env([
            "--workspace", str(ws), "--apply", "--purge-native",
            "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
        ])
        self.assertEqual(p_di_pref.returncode, 0, msg=p_di_pref.stdout + p_di_pref.stderr)
        d_di_pref = json.loads(p_di_pref.stdout)
        self.assertEqual(d_di_pref["executed"], [])
        self.assertEqual({x["sessionKey"]: x["reason"] for x in d_di_pref["protected"]}.get("kid"), "delete_info_failed")
        self.assertEqual([c for c in self.read_mock_calls() if "delete" in c["args"]], [])

        # 2. delete-info with explicit null / empty string identity keys -> delete_info_session_mismatch, 0 delete calls
        di_null_cases = [
            ("sessionKey_null", {"worktreePath": None, "sessionKey": None}),
            ("session_key_null", {"worktreePath": None, "session_key": None}),
            ("key_null", {"worktreePath": None, "key": None}),
            ("id_null", {"worktreePath": None, "id": None}),
            ("sessionKey_empty", {"worktreePath": None, "sessionKey": ""}),
        ]
        for label, payload in di_null_cases:
            if self.log_file.exists():
                self.log_file.unlink()
            self.set_behavior({
                "sessions": [{"sessionKey": "kid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}],
                "delete_info_by_key": {"kid": {"rc": 0, "json": payload}},
            })
            p = self._run_ms_clean_env([
                "--workspace", str(ws), "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p.returncode, 0, msg=f"delete-info {label}: {p.stdout}\n{p.stderr}")
            d = json.loads(p.stdout)
            self.assertEqual(d["executed"], [], msg=f"delete-info {label} must not execute")
            self.assertEqual(
                {x["sessionKey"]: x["reason"] for x in d["protected"]}.get("kid"),
                "delete_info_session_mismatch",
                msg=f"delete-info {label}: {d}",
            )
            self.assertEqual([c for c in self.read_mock_calls() if "delete" in c["args"]], [])

        # 3. delete AND archive with non-JSON prefix or explicit null/empty identity key -> host_action_unconfirmed, rc=1, ok=False
        act_bad_specs = [
            ("prefix_non_json", {"rc": 0, "raw_stdout": 'error: {"ok": true}\n'}),
            ("sessionKey_null", {"rc": 0, "json": {"ok": True, "sessionKey": None}}),
            ("session_key_null", {"rc": 0, "json": {"ok": True, "session_key": None}}),
            ("key_null", {"rc": 0, "json": {"ok": True, "key": None}}),
            ("id_null", {"rc": 0, "json": {"ok": True, "id": None}}),
            ("sessionKey_empty", {"rc": 0, "json": {"ok": True, "sessionKey": ""}}),
        ]
        for action, extra_flags, key_map_field in (
            ("delete", ["--purge-native"], "delete_by_key"),
            ("archive", [], "archive_by_key"),
        ):
            for label, spec in act_bad_specs:
                self.set_behavior({
                    "sessions": [{"sessionKey": "kid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}],
                    key_map_field: {"kid": spec},
                })
                p = self._run_ms_clean_env([
                    "--workspace", str(ws), "--action", action, "--apply", *extra_flags,
                    "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
                ])
                self.assertEqual(p.returncode, 1, msg=f"{action} {label} must return rc=1: {p.stdout}")
                d = json.loads(p.stdout)
                self.assertFalse(d["ok"], msg=f"{action} {label} must set ok=False")
                self.assertEqual(d["executed"], [], msg=f"{action} {label} must have empty executed[]")
                self.assertEqual(len(d["errors"]), 1, msg=f"{action} {label}: {d}")
                self.assertEqual(d["errors"][0]["reason"], "host_action_unconfirmed", msg=f"{action} {label}: {d}")

        # 4. Positive control: {"ok": true} (no identity key) AND {"ok": true, "sessionKey": "kid"} -> executed=1, rc=0, ok=True
        for action, extra_flags, key_map_field in (
            ("delete", ["--purge-native"], "delete_by_key"),
            ("archive", [], "archive_by_key"),
        ):
            for receipt in ({"ok": True}, {"ok": True, "sessionKey": "kid"}):
                self.set_behavior({
                    "sessions": [{"sessionKey": "kid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}],
                    key_map_field: {"kid": {"rc": 0, "json": receipt}},
                })
                p_ok = self._run_ms_clean_env([
                    "--workspace", str(ws), "--action", action, "--apply", *extra_flags,
                    "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
                ])
                self.assertEqual(p_ok.returncode, 0, msg=f"{action} {receipt}: {p_ok.stdout}\n{p_ok.stderr}")
                dp = json.loads(p_ok.stdout)
                self.assertTrue(dp["ok"])
                self.assertEqual(len(dp["executed"]), 1)
                self.assertEqual(dp["executed"][0]["sessionKey"], "kid")
                self.assertEqual(dp["errors"], [])

    def test_r6_ledger_three_container_union_cross_type_fail_closed(self) -> None:
        ws = self.tmp / "ws_r6_union_ledgers"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)
        (cards_dir / "T1_closed.md").write_text(
            make_card_text(card_id="T1", status="✅已收口"), encoding="utf-8", newline="\n"
        )
        (cards_dir / "T2_open.md").write_text(
            make_card_text(card_id="T2", status="⏳执行中"), encoding="utf-8", newline="\n"
        )
        disp_path = self.state_dir / "executor-dispatcher-state.json"
        rev_path = self.state_dir / "review-dispatcher-state.json"

        self.set_behavior({
            "sessions": [
                {"sessionKey": "kid", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
            ]
        })

        valid_disp_t1 = {
            "version": 1,
            "records": {
                "fp_t1": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
            },
        }
        valid_rev_empty = {"version": 1, "triggered": {}, "records": {}}
        non_dict_values: list[tuple[str, object]] = [
            ("empty_list", []),
            ("nonempty_list", [{"card_id": "T2", "workspace": str(ws), "status": "success", "sessionKey": "kid"}]),
            ("null", None),
            ("str", "bad"),
            ("int", 42),
            ("bool", True),
        ]

        # 1. Dispatch ledger has valid records={} + cross-type non-dict triggered -> ledger_corrupted, rc=1, 0 host calls, 0 delete
        for label, bad_val in non_dict_values:
            if self.log_file.exists():
                self.log_file.unlink()
            bad_disp = dict(valid_disp_t1)
            bad_disp["triggered"] = bad_val
            disp_path.write_text(json.dumps(bad_disp, ensure_ascii=False), encoding="utf-8", newline="\n")
            rev_path.write_text(json.dumps(valid_rev_empty, ensure_ascii=False), encoding="utf-8", newline="\n")
            p = self._run_ms_clean_env([
                "--workspace", str(ws), "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p.returncode, 1, msg=f"disp triggered={label} must exit 1: {p.stdout}\n{p.stderr}")
            d = json.loads(p.stdout)
            self.assertFalse(d["ok"])
            self.assertEqual(d["executed"], [])
            self.assertTrue(any(e.get("reason") == "ledger_corrupted" for e in d["errors"]), msg=f"disp triggered={label}: {d}")
            self.assertEqual(self.read_mock_calls(), [], msg=f"disp triggered={label} must make 0 host calls")

        # 2. Review ledger has valid triggered={}/records={} + cross-type non-dict dispatches -> ledger_corrupted, rc=1, 0 host calls, 0 delete
        for label, bad_val in non_dict_values:
            if self.log_file.exists():
                self.log_file.unlink()
            bad_rev = dict(valid_rev_empty)
            bad_rev["dispatches"] = bad_val
            disp_path.write_text(json.dumps(valid_disp_t1, ensure_ascii=False), encoding="utf-8", newline="\n")
            rev_path.write_text(json.dumps(bad_rev, ensure_ascii=False), encoding="utf-8", newline="\n")
            p = self._run_ms_clean_env([
                "--workspace", str(ws), "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p.returncode, 1, msg=f"rev dispatches={label} must exit 1: {p.stdout}\n{p.stderr}")
            d = json.loads(p.stdout)
            self.assertFalse(d["ok"])
            self.assertEqual(d["executed"], [])
            self.assertTrue(any(e.get("reason") == "ledger_corrupted" for e in d["errors"]), msg=f"rev dispatches={label}: {d}")
            self.assertEqual(self.read_mock_calls(), [], msg=f"rev dispatches={label} must make 0 host calls")

        # 3. Cross-type valid dict containers holding an open T2 binding are merged and protect kid (not silently skipped)
        cross_merge_cases = [
            (
                "disp_cross_triggered_dict",
                {
                    "version": 1,
                    "records": {
                        "fp_t1": {"card_id": "T1", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
                    },
                    "triggered": {
                        "fp_t2": {"card_id": "T2", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
                    },
                },
                valid_rev_empty,
            ),
            (
                "rev_cross_dispatches_dict",
                valid_disp_t1,
                {
                    "version": 1,
                    "triggered": {},
                    "records": {},
                    "dispatches": {
                        "fp_t2": {"card_id": "T2", "workspace": str(ws), "status": "success", "sessionKey": "kid"},
                    },
                },
            ),
        ]
        for label, disp_obj, rev_obj in cross_merge_cases:
            if self.log_file.exists():
                self.log_file.unlink()
            disp_path.write_text(json.dumps(disp_obj, ensure_ascii=False), encoding="utf-8", newline="\n")
            rev_path.write_text(json.dumps(rev_obj, ensure_ascii=False), encoding="utf-8", newline="\n")
            p_m = self._run_ms_clean_env([
                "--workspace", str(ws), "--card", "T1", "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ])
            self.assertEqual(p_m.returncode, 0, msg=f"{label}: {p_m.stdout}\n{p_m.stderr}")
            dm = json.loads(p_m.stdout)
            self.assertTrue(dm["ok"])
            self.assertEqual(dm["executed"], [], msg=f"{label} must not delete kid bound to open T2")
            prot = {x["sessionKey"]: x["reason"] for x in dm["protected"]}
            self.assertEqual(prot.get("kid"), "open_card_active_session", msg=f"{label}: {dm}")
            del_calls = [c for c in self.read_mock_calls() if "delete" in c["args"]]
            self.assertEqual(del_calls, [], msg=f"{label} must make 0 delete calls")


class TestR3CommonMarkLexerMatrix(MirasimToolsTestBase):
    """Shared 3-script CommonMark-subset lexer parity + end-to-end CLI regression matrix (Item 1)."""

    @staticmethod
    def _build_repro_card(card_id: str, real_status: str, fake_status: str, trigger_prefix: str) -> str:
        return (
            f"# 任务卡 {card_id}：词法器回归\n\n"
            "> 产物类型：分析建模（须跨模型家族独立复核）\n\n"
            "## 示例说明\n\n"
            f"{trigger_prefix}\n\n"
            "## 进度回写\n\n"
            f"- 状态：{real_status}\n"
            "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-27）\n"
            "- 复核方：未开始\n"
            "- 主控：已建卡\n\n"
            "## 模板示例\n\n"
            "~~~text\n"
            "-->\n"
            "## 进度回写\n"
            f"- 状态：{fake_status}\n"
            "~~~\n\n"
            "## 📋 执行方派发提示词\n\n"
            "```text\n"
            f"执行 {card_id}\n"
            "```\n\n"
            "## 📋 独立复核提示词\n\n"
            "```text\n"
            f"复核 {card_id}\n"
            "```\n"
        )

    def test_r3_p0_shared_three_script_lexer_unit_parity_matrix(self) -> None:
        de_mod = self.load_module(DISPATCH_SCRIPT, "de_r3_lex_parity")
        tr_mod = self.load_module(TRIGGER_SCRIPT, "tr_r3_lex_parity")
        ms_mod = self.load_module(MANAGE_SESSIONS_SCRIPT, "ms_r3_lex_parity")

        cases: list[tuple[str, str, list[str], list[str]]] = [
            (
                "4space_indent_comment_open_plus_fenced_close",
                self._build_repro_card("T1", "⏳执行中", "✅已收口", "    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "tab_indent_comment_open_plus_fenced_close",
                self._build_repro_card("T2", "🟡待复核", "✅已收口", "\t<!--"),
                ["## 进度回写", "- 状态：🟡待复核"],
                ["- 状态：✅已收口"],
            ),
            (
                "2space_tab_4col_indent_comment_open",
                self._build_repro_card("T3", "✅已收口", "🔵待收口", "  \t<!--"),
                ["## 进度回写", "- 状态：✅已收口"],
                ["- 状态：🔵待收口"],
            ),
            (
                "odd_1_backslash_escaped_comment_open",
                self._build_repro_card("T4", "⬜可派", "🟡待复核", "\\<!--"),
                ["## 进度回写", "- 状态：⬜可派"],
                ["- 状态：🟡待复核"],
            ),
            (
                "odd_3_backslash_escaped_comment_open",
                self._build_repro_card("T5", "⏳执行中", "✅已收口", "\\\\\\<!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "even_2_backslash_real_comment",
                "# T6\n\n\\\\<!--\n## 进度回写\n- 状态：✅已收口\n-->\n\n## 进度回写\n- 状态：⏳执行中\n",
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "indented_code_block_fake_progress_section",
                "# T7\n\n示例：\n\n    ## 进度回写\n    - 状态：✅已收口\n\n## 进度回写\n- 状态：⏳执行中\n",
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "indented_code_after_heading_and_thematic_break",
                "# T8\n---\n\t## 进度回写\n\t- 状态：✅已收口\n\n## 进度回写\n- 状态：⬜可派\n",
                ["## 进度回写", "- 状态：⬜可派"],
                ["- 状态：✅已收口"],
            ),
            (
                "paragraph_continuation_4space_is_real_comment",
                "# T9\n\n普通段落开头\n    <!--\n## 进度回写\n- 状态：✅已收口\n-->\n\n## 进度回写\n- 状态：⏳执行中\n",
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "3space_indent_is_real_comment_not_code",
                "# T10\n\n   <!--\n## 进度回写\n- 状态：✅已收口\n-->\n\n## 进度回写\n- 状态：🟡待复核\n",
                ["## 进度回写", "- 状态：🟡待复核"],
                ["- 状态：✅已收口"],
            ),
        ]

        for name, sample, must_contain, must_not_contain in cases:
            expected_len = len(sample.splitlines())
            for keep_fences in (False, True):
                de_lines = de_mod._lex_markdown_lines(sample, keep_fences=keep_fences)
                tr_lines = tr_mod._lex_markdown_lines(sample, keep_fences=keep_fences)
                ms_lines = ms_mod._lex_markdown_lines(sample, keep_fences=keep_fences)
                self.assertEqual(len(de_lines), expected_len, msg=f"{name} keep_fences={keep_fences}")
                self.assertEqual(de_lines, tr_lines, msg=f"dispatch vs trigger mismatch on {name} keep_fences={keep_fences}")
                self.assertEqual(de_lines, ms_lines, msg=f"dispatch vs sessions mismatch on {name} keep_fences={keep_fences}")

            de_vis = de_mod.strip_fenced_and_html_comments(sample)
            tr_vis = tr_mod.strip_fenced_and_html_comments(sample)
            ms_vis_lines = ms_mod._strip_fences_and_comments(sample)
            ms_vis = "\n".join(ms_vis_lines)
            self.assertEqual(de_vis, tr_vis, msg=f"strip mismatch dispatch vs trigger on {name}")
            self.assertEqual(de_vis, ms_vis, msg=f"strip mismatch dispatch vs sessions on {name}")
            self.assertEqual(len(ms_vis_lines), expected_len, msg=f"sessions strip line count mismatch on {name}")
            for tok in must_contain:
                self.assertIn(tok, de_vis, msg=f"{name}: missing expected visible token {tok!r}\n{de_vis}")
            for tok in must_not_contain:
                self.assertNotIn(tok, de_vis, msg=f"{name}: leaked stripped token {tok!r}\n{de_vis}")

    def test_r3_p0_shared_three_script_lexer_e2e_cli_regression(self) -> None:
        ws = self.tmp / "ws_r3_lex_e2e"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)

        # 1. manage_sessions E2E: open cards with 4-space/tab/backslash/indented-code spoofs -> 0 delete calls; closed positive control deleted
        ms_spoof_specs = [
            ("TM1", self._build_repro_card("TM1", "⏳执行中", "✅已收口", "    <!--")),
            ("TM2", self._build_repro_card("TM2", "🟡待复核", "✅已收口", "\t<!--")),
            ("TM3", self._build_repro_card("TM3", "⏳执行中", "✅已收口", "\\<!--")),
            ("TM4", self._build_repro_card("TM4", "⏳执行中", "✅已收口", "\\\\\\<!--")),
            ("TM5", "# 任务卡 TM5\n\n示例：\n\n    ## 进度回写\n    - 状态：✅已收口\n\n## 进度回写\n- 状态：⏳执行中\n"),
        ]
        for cid, txt in ms_spoof_specs:
            (cards_dir / f"{cid}_work.md").write_text(txt, encoding="utf-8", newline="\n")
        (cards_dir / "TM6_closed_ok.md").write_text(
            self._build_repro_card("TM6", "✅已收口", "⏳执行中", "    <!--"),
            encoding="utf-8",
            newline="\n",
        )
        (self.state_dir / "executor-dispatcher-state.json").write_text(
            json.dumps({
                "version": 1,
                "records": {
                    f"fp_{cid}": {"card_id": cid, "workspace": str(ws), "status": "success", "sessionKey": f"s-{cid}"}
                    for cid in ("TM1", "TM2", "TM3", "TM4", "TM5", "TM6")
                },
            }, ensure_ascii=False),
            encoding="utf-8",
            newline="\n",
        )
        self.set_behavior({
            "sessions": [
                {"sessionKey": f"s-{cid}", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"}
                for cid in ("TM1", "TM2", "TM3", "TM4", "TM5", "TM6")
            ]
        })
        p_ms = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_ms.returncode, 0, msg=p_ms.stdout + p_ms.stderr)
        dms = json.loads(p_ms.stdout)
        self.assertEqual({e["sessionKey"] for e in dms["executed"]}, {"s-TM6"})
        prot = {x["sessionKey"]: x["reason"] for x in dms["protected"]}
        for cid in ("TM1", "TM2", "TM3", "TM4", "TM5"):
            self.assertEqual(prot[f"s-{cid}"], "open_card_active_session", msg=f"{cid} must be protected")
        deleted_keys = [
            c["args"][c["args"].index("--session") + 1]
            for c in self.read_mock_calls()
            if "delete" in c["args"] and "--session" in c["args"]
        ]
        self.assertEqual(deleted_keys, ["s-TM6"])

        # 2. dispatch_executor E2E: closed cards with spoofed 🔵待收口/🟡待复核 -> blocked with 0 contracts leaked
        de_state_dir = self.tmp / "de_r3_lex_state_dir"
        de_state_dir.mkdir(parents=True, exist_ok=True)
        td_card = cards_dir / "TD1_work.md"
        td_card.write_text(make_card_text(card_id="TD1", status="⬜可派"), encoding="utf-8", newline="\n")
        p_init_dry = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD1",
                "--agent", "antigravity", "--model", "gemini-4-neon",
                "--mode", "mcp-lock", "--dry-run",
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_init_dry.returncode, 0, msg=p_init_dry.stdout + p_init_dry.stderr)
        init_nonce = json.loads(p_init_dry.stdout)["nonce"]
        p_init_cf = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD1",
                "--confirm-nonce", init_nonce,
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_init_cf.returncode, 0, msg=p_init_cf.stdout + p_init_cf.stderr)
        parent_fp = json.loads(p_init_cf.stdout)["fp"]
        p_init_cm = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--commit", "--fp", parent_fp, "--session-key", "antigravity:parent-td",
                "--state-dir", str(de_state_dir),
            ],
        )
        self.assertEqual(p_init_cm.returncode, 0, msg=p_init_cm.stdout + p_init_cm.stderr)

        de_ledger_path = de_state_dir / "executor-dispatcher-state.json"
        orig_de_ledger_bytes = de_ledger_path.read_bytes()
        conf_dir = de_state_dir / "confirmations"
        orig_conf_files = sorted(p.name for p in conf_dir.glob("*")) if conf_dir.is_dir() else []
        if self.log_file.exists():
            self.log_file.unlink()

        for idx, prefix in enumerate(("    <!--", "\t<!--", "\\<!--", "\\\\\\<!--")):
            td_card.write_text(
                self._build_repro_card("TD1", "✅已收口", "🔵待收口", prefix),
                encoding="utf-8",
                newline="\n",
            )
            p_de = self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TD1",
                    "--agent", "antigravity", "--model", "gemini-4-neon",
                    "--rework", "--parent-fp", parent_fp, "--dry-run",
                    "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
                ],
            )
            self.assertEqual(p_de.returncode, 1, msg=f"dispatch spoof #{idx} must block: {p_de.stdout}\n{p_de.stderr}")
            self.assertIn("[BLOCKED] G2 返修状态门控失败", p_de.stderr)
            self.assertIn("✅已收口", p_de.stderr)
            self.assertNotIn("DRY_RUN_CONFIRMATION_CREATED", p_de.stdout)
            self.assertEqual(de_ledger_path.read_bytes(), orig_de_ledger_bytes, msg=f"dispatch spoof #{idx} mutated ledger")
            cur_conf_files = sorted(p.name for p in conf_dir.glob("*")) if conf_dir.is_dir() else []
            self.assertEqual(cur_conf_files, orig_conf_files, msg=f"dispatch spoof #{idx} leaked contract")
            self.assertEqual(self.read_mock_calls(), [], msg=f"dispatch spoof #{idx} made unexpected host call")

        # Indented code fake progress section on closed card
        td_card.write_text(
            "# 任务卡 TD1\n\n示例：\n\n    ## 进度回写\n    - 状态：🔵待收口\n\n## 进度回写\n- 状态：✅已收口\n\n## 📋 执行方派发提示词\n\n```text\nGo\n```\n",
            encoding="utf-8",
            newline="\n",
        )
        p_de_ind = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD1",
                "--agent", "antigravity", "--model", "gemini-4-neon",
                "--rework", "--parent-fp", parent_fp, "--dry-run",
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_de_ind.returncode, 1, msg=p_de_ind.stdout + p_de_ind.stderr)
        self.assertIn("[BLOCKED] G2 返修状态门控失败", p_de_ind.stderr)
        self.assertIn("✅已收口", p_de_ind.stderr)
        self.assertNotIn("DRY_RUN_CONFIRMATION_CREATED", p_de_ind.stdout)
        self.assertEqual(de_ledger_path.read_bytes(), orig_de_ledger_bytes)
        cur_conf_files = sorted(p.name for p in conf_dir.glob("*")) if conf_dir.is_dir() else []
        self.assertEqual(cur_conf_files, orig_conf_files)
        self.assertEqual(self.read_mock_calls(), [])

        # Positive control: real 🔵待收口 card with indented <!-- + fenced fake ✅已收口 passes --dry-run --rework
        td_card.write_text(
            self._build_repro_card("TD1", "🔵待收口", "✅已收口", "    <!--"),
            encoding="utf-8",
            newline="\n",
        )
        p_de_ok = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD1",
                "--agent", "antigravity", "--model", "gemini-4-neon",
                "--rework", "--parent-fp", parent_fp, "--dry-run",
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_de_ok.returncode, 0, msg=p_de_ok.stdout + p_de_ok.stderr)
        self.assertEqual(json.loads(p_de_ok.stdout)["action"], "DRY_RUN_CONFIRMATION_CREATED")

        # 3. trigger_review E2E: non-pending cards (⬜可派 / ✅已收口) with spoofs -> blocked in both --dry-run and --mode mcp-lock with 0 locks
        tr_state = self.tmp / "tr_r3_lex_state.json"
        tr_card = cards_dir / "TR1_work.md"
        if self.log_file.exists():
            self.log_file.unlink()
        for idx, (real_st, prefix) in enumerate((
            ("⬜可派", "    <!--"),
            ("⬜可派", "\t<!--"),
            ("⬜可派", "\\<!--"),
            ("✅已收口", "\\\\\\<!--"),
        )):
            tr_card.write_text(
                self._build_repro_card("TR1", real_st, "🟡待复核", prefix),
                encoding="utf-8",
                newline="\n",
            )
            for mode_args in (["--dry-run"], ["--mode", "mcp-lock"]):
                p_tr = self.run_script(
                    TRIGGER_SCRIPT,
                    [
                        "--workspace", str(ws), "--card", "TR1",
                        "--config", str(self.config_path), "--state-path", str(tr_state),
                        "--mirasim-cmd", str(self.mock_cli), "--skip-check", *mode_args,
                    ],
                )
                self.assertNotEqual(p_tr.returncode, 0, msg=f"trigger spoof #{idx} {mode_args} must block: {p_tr.stdout}")
                self.assertFalse(tr_state.exists(), msg=f"trigger spoof #{idx} {mode_args} created lock")
                self.assertEqual(self.read_mock_calls(), [], msg=f"trigger spoof #{idx} {mode_args} made host call")

        # Indented code fake 🟡待复核 on ⬜可派 card
        tr_card.write_text(
            "# 任务卡 TR1\n\n示例：\n\n    ## 进度回写\n    - 状态：🟡待复核\n\n## 进度回写\n- 状态：⬜可派\n- 执行方：模型 Gemini 4 Neon / 家族：【Google】\n\n## 📋 独立复核提示词\n\n```text\nReview\n```\n",
            encoding="utf-8",
            newline="\n",
        )
        p_tr_ind = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR1",
                "--config", str(self.config_path), "--state-path", str(tr_state),
                "--mirasim-cmd", str(self.mock_cli), "--skip-check", "--mode", "mcp-lock",
            ],
        )
        self.assertNotEqual(p_tr_ind.returncode, 0)
        self.assertFalse(tr_state.exists())
        self.assertEqual(self.read_mock_calls(), [])

        # Positive control: real 🟡待复核 card with indented <!-- + fenced fake ✅已收口 passes --dry-run
        tr_card.write_text(
            self._build_repro_card("TR1", "🟡待复核", "✅已收口", "    <!--"),
            encoding="utf-8",
            newline="\n",
        )
        p_tr_ok = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR1",
                "--config", str(self.config_path), "--state-path", str(tr_state),
                "--skip-check", "--dry-run",
            ],
        )
        self.assertEqual(p_tr_ok.returncode, 0, msg=p_tr_ok.stdout + p_tr_ok.stderr)

    def test_r4_p0_shared_three_script_lexer_setext_bq_linkref_html345_parity_matrix(self) -> None:
        de_mod = self.load_module(DISPATCH_SCRIPT, "de_r4_lex_parity")
        tr_mod = self.load_module(TRIGGER_SCRIPT, "tr_r4_lex_parity")
        ms_mod = self.load_module(MANAGE_SESSIONS_SCRIPT, "ms_r4_lex_parity")

        def _setext_card(prefix: str, real_status: str = "⏳执行中", fake_status: str = "✅已收口") -> str:
            return (
                "# 任务卡 TSET：词法器 R4 边界矩阵\n\n"
                "> 产物类型：分析建模（须跨模型家族独立复核）\n\n"
                f"{prefix}\n\n"
                "## 进度回写\n\n"
                f"- 状态：{real_status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-27）\n\n"
                "~~~text\n"
                "-->\n"
                "## 进度回写\n"
                f"- 状态：{fake_status}\n"
                "~~~\n"
            )

        cases: list[tuple[str, str, list[str], list[str]]] = [
            (
                "setext_single_para_eq3",
                _setext_card("说明\n===\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "setext_single_para_dash3",
                _setext_card("说明\n---\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "setext_single_para_eq1",
                _setext_card("说明\n=\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "setext_single_para_dash1",
                _setext_card("说明\n-\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "setext_multi_para_eq3",
                _setext_card("第一行段落\n第二行段落\n===\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "setext_multi_para_dash3",
                _setext_card("第一行段落\n第二行段落\n---\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "standalone_eq3_not_setext_opens_real_comment",
                "# TNEG\n\n===\n    <!--\n## 进度回写\n- 状态：✅已收口\n-->\n\n## 进度回写\n- 状态：⏳执行中\n",
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "blockquote_setext_eq3",
                _setext_card("> title\n> ===\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "blockquote_setext_dash3",
                _setext_card("> title\n> ---\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "blockquote_empty_then_4sp_comment",
                _setext_card(">\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "blockquote_atx_then_4sp_comment",
                _setext_card("> # h\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "blockquote_hr_then_4sp_comment",
                _setext_card("> ---\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "link_ref_def_single_line",
                _setext_card("[foo]: /url\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "link_ref_def_multiline_title",
                _setext_card('[foo]: /url\n"title"\n    <!--'),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "html_type3_pi_single_line",
                _setext_card('<?xml version="1.0"?>\n    <!--'),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "html_type3_pi_multiline",
                _setext_card("<?php\necho 1;\n?>\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "html_type4_doctype",
                _setext_card("<!DOCTYPE html>\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "html_type5_cdata_single_line",
                _setext_card("<![CDATA[hello]]>\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "html_type5_cdata_multiline",
                _setext_card("<![CDATA[\nhello\n]]>\n    <!--"),
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
            (
                "inline_comment_continuation_inside_paragraph",
                "# TINL\n\npara\n    <!-- c -->\n    <!--\n## 进度回写\n- 状态：✅已收口\n-->\n\n## 进度回写\n- 状态：⏳执行中\n",
                ["## 进度回写", "- 状态：⏳执行中"],
                ["- 状态：✅已收口"],
            ),
        ]

        for name, sample, must_contain, must_not_contain in cases:
            expected_len = len(sample.splitlines())
            for keep_fences in (False, True):
                de_lines = de_mod._lex_markdown_lines(sample, keep_fences=keep_fences)
                tr_lines = tr_mod._lex_markdown_lines(sample, keep_fences=keep_fences)
                ms_lines = ms_mod._lex_markdown_lines(sample, keep_fences=keep_fences)
                self.assertEqual(len(de_lines), expected_len, msg=f"{name} keep_fences={keep_fences}")
                self.assertEqual(de_lines, tr_lines, msg=f"dispatch vs trigger mismatch on {name} keep_fences={keep_fences}")
                self.assertEqual(de_lines, ms_lines, msg=f"dispatch vs sessions mismatch on {name} keep_fences={keep_fences}")

            de_vis = de_mod.strip_fenced_and_html_comments(sample)
            tr_vis = tr_mod.strip_fenced_and_html_comments(sample)
            ms_vis_lines = ms_mod._strip_fences_and_comments(sample)
            ms_vis = "\n".join(ms_vis_lines)
            self.assertEqual(de_vis, tr_vis, msg=f"strip mismatch dispatch vs trigger on {name}")
            self.assertEqual(de_vis, ms_vis, msg=f"strip mismatch dispatch vs sessions on {name}")
            self.assertEqual(len(ms_vis_lines), expected_len, msg=f"sessions strip len mismatch on {name}")
            for tok in must_contain:
                self.assertIn(tok, de_vis, msg=f"{name}: missing visible token {tok!r}\n{de_vis}")
            for tok in must_not_contain:
                self.assertNotIn(tok, de_vis, msg=f"{name}: leaked stripped token {tok!r}\n{de_vis}")

    def test_r4_p0_setext_three_script_cli_e2e_regression(self) -> None:
        ws = self.tmp / "ws_r4_setext_e2e"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)

        def _exact_setext_repro(card_id: str, real_status: str, fake_status: str, underline: str = "===") -> str:
            return (
                f"# 任务卡 {card_id}：Setext E2E 回归\n\n"
                "> 产物类型：分析建模（须跨模型家族独立复核）\n\n"
                "说明\n"
                f"{underline}\n"
                "    <!--\n\n"
                "## 进度回写\n\n"
                f"- 状态：{real_status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-27）\n"
                "- 复核方：未开始\n"
                "- 主控：已建卡\n\n"
                "~~~text\n"
                "-->\n"
                "## 进度回写\n"
                f"- 状态：{fake_status}\n"
                "~~~\n\n"
                "## 📋 执行方派发提示词\n\n"
                "```text\n"
                f"执行 {card_id}\n"
                "```\n\n"
                "## 📋 独立复核提示词\n\n"
                "```text\n"
                f"复核 {card_id}\n"
                "```\n"
            )

        # 1. manage_sessions E2E: Setext (=== and ---) on real ⏳执行中 + fake ✅已收口 -> 0 host delete
        (cards_dir / "TS1_open_eq.md").write_text(_exact_setext_repro("TS1", "⏳执行中", "✅已收口", "==="), encoding="utf-8", newline="\n")
        (cards_dir / "TS2_open_dash.md").write_text(_exact_setext_repro("TS2", "⏳执行中", "✅已收口", "---"), encoding="utf-8", newline="\n")
        (cards_dir / "TS3_closed_ok.md").write_text(_exact_setext_repro("TS3", "✅已收口", "⏳执行中", "==="), encoding="utf-8", newline="\n")
        (self.state_dir / "executor-dispatcher-state.json").write_text(json.dumps({
            "version": 1,
            "records": {
                "fp_ts1": {"card_id": "TS1", "workspace": str(ws), "status": "success", "sessionKey": "kid-eq"},
                "fp_ts2": {"card_id": "TS2", "workspace": str(ws), "status": "success", "sessionKey": "kid-dash"},
                "fp_ts3": {"card_id": "TS3", "workspace": str(ws), "status": "success", "sessionKey": "kid-closed"},
            },
        }, ensure_ascii=False), encoding="utf-8", newline="\n")
        self.set_behavior({
            "sessions": [
                {"sessionKey": "kid-eq", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "kid-dash", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
                {"sessionKey": "kid-closed", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"},
            ]
        })
        p_ms = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_ms.returncode, 0, msg=p_ms.stdout + p_ms.stderr)
        dms = json.loads(p_ms.stdout)
        self.assertEqual([e["sessionKey"] for e in dms["executed"]], ["kid-closed"])
        prot = {x["sessionKey"]: x["reason"] for x in dms["protected"]}
        self.assertEqual(prot["kid-eq"], "open_card_active_session")
        self.assertEqual(prot["kid-dash"], "open_card_active_session")
        del_keys = [
            c["args"][c["args"].index("--session") + 1]
            for c in self.read_mock_calls()
            if "delete" in c["args"] and "--session" in c["args"]
        ]
        self.assertEqual(del_keys, ["kid-closed"])

        # 2. dispatch_executor E2E: real ✅已收口 + Setext + fake 🔵待收口 -> blocked with 0 contracts
        de_state_dir = self.tmp / "de_r4_setext_state"
        de_state_dir.mkdir(parents=True, exist_ok=True)
        td_card = cards_dir / "TD4_work.md"
        td_card.write_text(make_card_text(card_id="TD4", status="⬜可派"), encoding="utf-8", newline="\n")
        p_init_dry = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD4",
                "--agent", "antigravity", "--model", "gemini-4-neon",
                "--mode", "mcp-lock", "--dry-run",
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_init_dry.returncode, 0, msg=p_init_dry.stdout + p_init_dry.stderr)
        init_nonce = json.loads(p_init_dry.stdout)["nonce"]
        p_init_cf = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD4",
                "--confirm-nonce", init_nonce,
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_init_cf.returncode, 0, msg=p_init_cf.stdout + p_init_cf.stderr)
        parent_fp = json.loads(p_init_cf.stdout)["fp"]
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--commit", "--fp", parent_fp, "--session-key", "antigravity:parent-td4", "--state-dir", str(de_state_dir)],
        ).returncode, 0)

        orig_de_files = sorted(str(p.relative_to(de_state_dir)) for p in de_state_dir.rglob("*") if p.is_file())
        orig_de_ledger = (de_state_dir / "executor-dispatcher-state.json").read_bytes()
        if self.log_file.exists():
            self.log_file.unlink()

        for underline in ("===", "---", "="):
            td_card.write_text(_exact_setext_repro("TD4", "✅已收口", "🔵待收口", underline), encoding="utf-8", newline="\n")
            p_de = self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TD4",
                    "--agent", "antigravity", "--model", "gemini-4-neon",
                    "--rework", "--parent-fp", parent_fp, "--dry-run",
                    "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
                ],
            )
            self.assertEqual(p_de.returncode, 1, msg=f"dispatch Setext {underline!r} must block: {p_de.stdout}\n{p_de.stderr}")
            self.assertIn("[BLOCKED] G2 返修状态门控失败", p_de.stderr)
            self.assertIn("✅已收口", p_de.stderr)
            self.assertNotIn("DRY_RUN_CONFIRMATION_CREATED", p_de.stdout)
            cur_de_files = sorted(str(p.relative_to(de_state_dir)) for p in de_state_dir.rglob("*") if p.is_file())
            self.assertEqual(cur_de_files, orig_de_files, msg=f"dispatch Setext {underline!r} leaked contract file")
            self.assertEqual((de_state_dir / "executor-dispatcher-state.json").read_bytes(), orig_de_ledger)
            self.assertEqual(self.read_mock_calls(), [])

        # Positive control: real 🔵待收口 + Setext + fake ✅已收口 passes --dry-run --rework
        td_card.write_text(_exact_setext_repro("TD4", "🔵待收口", "✅已收口", "==="), encoding="utf-8", newline="\n")
        p_de_ok = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD4",
                "--agent", "antigravity", "--model", "gemini-4-neon",
                "--rework", "--parent-fp", parent_fp, "--dry-run",
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_de_ok.returncode, 0, msg=p_de_ok.stdout + p_de_ok.stderr)
        self.assertEqual(json.loads(p_de_ok.stdout)["action"], "DRY_RUN_CONFIRMATION_CREATED")

        # 3. trigger_review E2E: real ✅已收口 + Setext + fake 🟡待复核 -> blocked with 0 lock
        tr_state = self.tmp / "tr_r4_setext_state.json"
        tr_locks = self.tmp / "tr_r4_setext_locks"
        tr_card = cards_dir / "TR4_work.md"
        if self.log_file.exists():
            self.log_file.unlink()

        for underline in ("===", "---", "="):
            tr_card.write_text(_exact_setext_repro("TR4", "✅已收口", "🟡待复核", underline), encoding="utf-8", newline="\n")
            p_tr = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TR4",
                    "--config", str(self.config_path),
                    "--state-path", str(tr_state),
                    "--lock-dir", str(tr_locks),
                    "--mirasim-cmd", str(self.mock_cli),
                    "--skip-check", "--mode", "mcp-lock",
                ],
            )
            self.assertNotEqual(p_tr.returncode, 0, msg=f"trigger Setext {underline!r} must block: {p_tr.stdout}")
            self.assertNotIn("LOCKED_FOR_MCP", p_tr.stdout)
            self.assertFalse(tr_state.exists(), msg=f"trigger Setext {underline!r} created state ledger")
            self.assertFalse(tr_locks.exists() and any(tr_locks.iterdir()), msg=f"trigger Setext {underline!r} created lock")
            self.assertEqual(self.read_mock_calls(), [])

        # Positive control: real 🟡待复核 + Setext + fake ✅已收口 passes --mode mcp-lock --dry-run
        tr_card.write_text(_exact_setext_repro("TR4", "🟡待复核", "✅已收口", "==="), encoding="utf-8", newline="\n")
        p_tr_ok = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR4",
                "--config", str(self.config_path),
                "--state-path", str(tr_state),
                "--lock-dir", str(tr_locks),
                "--mirasim-cmd", str(self.mock_cli),
                "--skip-check", "--mode", "mcp-lock", "--dry-run",
            ],
        )
        self.assertEqual(p_tr_ok.returncode, 0, msg=p_tr_ok.stdout + p_tr_ok.stderr)

    def test_r5_shared_three_script_lexer_regex_and_bq_lazy_code_fence_parity(self) -> None:
        de_mod = self.load_module(DISPATCH_SCRIPT, "de_r5_lex_parity")
        tr_mod = self.load_module(TRIGGER_SCRIPT, "tr_r5_lex_parity")
        ms_mod = self.load_module(MANAGE_SESSIONS_SCRIPT, "ms_r5_lex_parity")

        # 1. All 9 shared CommonMark lexer regexes must match identically across all 3 scripts
        regex_names = (
            "_ATX_HEADING_RE",
            "_THEMATIC_BREAK_RE",
            "_SETEXT_UNDERLINE_RE",
            "_LINK_REF_DEF_RE",
            "_LINK_REF_TITLE_ONLY_RE",
            "_HTML1_OPEN_RE",
            "_HTML3_OPEN_RE",
            "_HTML4_OPEN_RE",
            "_HTML5_OPEN_RE",
        )
        for rname in regex_names:
            de_re = getattr(de_mod, rname)
            tr_re = getattr(tr_mod, rname)
            ms_re = getattr(ms_mod, rname)
            self.assertEqual((de_re.pattern, de_re.flags), (tr_re.pattern, tr_re.flags), msg=f"dispatch vs trigger regex {rname}")
            self.assertEqual((de_re.pattern, de_re.flags), (ms_re.pattern, ms_re.flags), msg=f"dispatch vs sessions regex {rname}")

        def _card_with_indented_code_comment(prefix: str, real_status: str = "⏳执行中", fake_status: str = "✅已收口") -> str:
            return (
                "# 任务卡 TR5LEX：词法器 R5 矩阵\n\n"
                "> 产物类型：分析建模（须跨模型家族独立复核）\n\n"
                f"{prefix}\n\n"
                "## 进度回写\n\n"
                f"- 状态：{real_status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-27）\n\n"
                "~~~text\n"
                "-->\n"
                "## 进度回写\n"
                f"- 状态：{fake_status}\n"
                "~~~\n"
            )

        def _card_with_real_comment_control(prefix: str) -> str:
            return (
                "# 任务卡 TR5NEG：负向 CommonMark 对照\n\n"
                f"{prefix}\n"
                "## 进度回写\n"
                "- 状态：✅已收口\n"
                "-->\n\n"
                "## 进度回写\n"
                "- 状态：⏳执行中\n"
            )

        cases: list[tuple[str, str, list[str], list[str]]] = [
            ("bq_lazy_setext_eq3", _card_with_indented_code_comment("> foo\nbar\n> ===\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("bq_lazy_setext_dash3", _card_with_indented_code_comment("> foo\nbar\n> ---\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("bq_indented_lazy_setext_eq3", _card_with_indented_code_comment("> foo\n    bar\n> ===\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("nested_bq_lazy_setext_eq3", _card_with_indented_code_comment("> > foo\nbar\n> > ===\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("nested_bq_partial_lazy_setext_eq3", _card_with_indented_code_comment("> > foo\n> bar\n> > ===\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("bq_4space_indented_code", _card_with_indented_code_comment(">     <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("nested_bq_4space_indented_code", _card_with_indented_code_comment("> >     <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("bq_tabstop_indented_code", _card_with_indented_code_comment(">\t\t<!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("bq_backtick_fence_closed_top_4sp", _card_with_indented_code_comment("> ```\n> <!--\n> ```\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("bq_tilde_fence_closed_bq_4sp", _card_with_indented_code_comment("> ~~~\n> <!--\n> ~~~\n>     <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("bq_tilde_fence_autoclosed_exit_bq", _card_with_indented_code_comment("> ~~~\n> <!--\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("top_tilde_fence_closed_4sp", _card_with_indented_code_comment("~~~\ncode\n~~~\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            # Negative CommonMark controls: `<!--` IS a real HTML comment stripping fake ✅已收口
            ("neg_lazy_setext_not_allowed", _card_with_real_comment_control("> foo\n===\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("neg_mid_bq_para_4sp_comment", _card_with_real_comment_control("> foo\n>     <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("neg_depth1_setext_cannot_close_depth2", _card_with_real_comment_control("> > foo\n> ===\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("neg_new_bq_para_not_setext", _card_with_real_comment_control("foo\n> ===\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
        ]

        for name, sample, must_contain, must_not_contain in cases:
            expected_len = len(sample.splitlines())
            for keep_fences in (False, True):
                de_lines = de_mod._lex_markdown_lines(sample, keep_fences=keep_fences)
                tr_lines = tr_mod._lex_markdown_lines(sample, keep_fences=keep_fences)
                ms_lines = ms_mod._lex_markdown_lines(sample, keep_fences=keep_fences)
                self.assertEqual(len(de_lines), expected_len, msg=f"{name} keep_fences={keep_fences}")
                self.assertEqual(de_lines, tr_lines, msg=f"dispatch vs trigger mismatch on {name} keep_fences={keep_fences}")
                self.assertEqual(de_lines, ms_lines, msg=f"dispatch vs sessions mismatch on {name} keep_fences={keep_fences}")

            de_vis = de_mod.strip_fenced_and_html_comments(sample)
            tr_vis = tr_mod.strip_fenced_and_html_comments(sample)
            ms_vis = "\n".join(ms_mod._strip_fences_and_comments(sample))
            self.assertEqual(de_vis, tr_vis, msg=f"strip mismatch dispatch vs trigger on {name}")
            self.assertEqual(de_vis, ms_vis, msg=f"strip mismatch dispatch vs sessions on {name}")
            for tok in must_contain:
                self.assertIn(tok, de_vis, msg=f"{name}: missing visible token {tok!r}\n{de_vis}")
            for tok in must_not_contain:
                self.assertNotIn(tok, de_vis, msg=f"{name}: leaked stripped token {tok!r}\n{de_vis}")

    def test_r5_bq_lazy_code_fence_three_script_cli_e2e_regression(self) -> None:
        ws = self.tmp / "ws_r5_bq_e2e"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)

        prefixes = [
            ("bq_lazy_eq3", "> foo\nbar\n> ===\n    <!--"),
            ("bq_lazy_dash3", "> foo\nbar\n> ---\n    <!--"),
            ("nested_bq_lazy_eq3", "> > foo\nbar\n> > ===\n    <!--"),
            ("bq_4sp_code", ">     <!--"),
            ("bq_fence_closed_4sp", "> ```\n> <!--\n> ```\n    <!--"),
        ]

        def _r5_repro(card_id: str, prefix: str, real_status: str, fake_status: str) -> str:
            return (
                f"# 任务卡 {card_id}：R5 词法器 E2E 回归\n\n"
                "> 产物类型：分析建模（须跨模型家族独立复核）\n\n"
                f"{prefix}\n\n"
                "## 进度回写\n\n"
                f"- 状态：{real_status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-27）\n"
                "- 复核方：未开始\n"
                "- 主控：已建卡\n\n"
                "~~~text\n"
                "-->\n"
                "## 进度回写\n"
                f"- 状态：{fake_status}\n"
                "~~~\n\n"
                "## 📋 执行方派发提示词\n\n"
                "```text\n"
                f"执行 {card_id}\n"
                "```\n\n"
                "## 📋 独立复核提示词\n\n"
                "```text\n"
                f"复核 {card_id}\n"
                "```\n"
            )

        # 1. manage_sessions E2E: all 5 open ⏳执行中 cards with fake fenced ✅已收口 -> protected; closed positive control deleted
        ms_records: dict[str, dict] = {}
        ms_sessions: list[dict] = []
        for idx, (label, pref) in enumerate(prefixes, start=1):
            cid = f"TM{idx}"
            (cards_dir / f"{cid}_{label}.md").write_text(
                _r5_repro(cid, pref, "⏳执行中", "✅已收口"), encoding="utf-8", newline="\n"
            )
            ms_records[f"fp_{cid}"] = {"card_id": cid, "workspace": str(ws), "status": "success", "sessionKey": f"kid-{label}"}
            ms_sessions.append({"sessionKey": f"kid-{label}", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"})
        (cards_dir / "TM9_closed_ok.md").write_text(
            _r5_repro("TM9", prefixes[0][1], "✅已收口", "⏳执行中"), encoding="utf-8", newline="\n"
        )
        ms_records["fp_TM9"] = {"card_id": "TM9", "workspace": str(ws), "status": "success", "sessionKey": "kid-closed"}
        ms_sessions.append({"sessionKey": "kid-closed", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"})

        (self.state_dir / "executor-dispatcher-state.json").write_text(
            json.dumps({"version": 1, "records": ms_records}, ensure_ascii=False), encoding="utf-8", newline="\n"
        )
        self.set_behavior({"sessions": ms_sessions})
        p_ms = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_ms.returncode, 0, msg=p_ms.stdout + p_ms.stderr)
        dms = json.loads(p_ms.stdout)
        self.assertEqual([e["sessionKey"] for e in dms["executed"]], ["kid-closed"])
        prot = {x["sessionKey"]: x["reason"] for x in dms["protected"]}
        for label, _ in prefixes:
            self.assertEqual(prot.get(f"kid-{label}"), "open_card_active_session", msg=f"R5 manage_sessions {label}: {dms}")
        del_keys = [
            c["args"][c["args"].index("--session") + 1]
            for c in self.read_mock_calls()
            if "delete" in c["args"] and "--session" in c["args"]
        ]
        self.assertEqual(del_keys, ["kid-closed"])

        # 2. dispatch_executor E2E: closed ✅已收口 + fake fenced 🔵待收口 -> blocked, 0 contract/nonce, ledger unchanged, 0 host calls
        de_state_dir = self.tmp / "de_r5_bq_state"
        de_state_dir.mkdir(parents=True, exist_ok=True)
        td_card = cards_dir / "TD5_work.md"
        td_card.write_text(make_card_text(card_id="TD5", status="⬜可派"), encoding="utf-8", newline="\n")
        p_init_dry = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD5",
                "--agent", "antigravity", "--model", "gemini-4-neon",
                "--mode", "mcp-lock", "--dry-run",
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_init_dry.returncode, 0, msg=p_init_dry.stdout + p_init_dry.stderr)
        init_nonce = json.loads(p_init_dry.stdout)["nonce"]
        p_init_cf = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD5",
                "--confirm-nonce", init_nonce,
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_init_cf.returncode, 0, msg=p_init_cf.stdout + p_init_cf.stderr)
        parent_fp = json.loads(p_init_cf.stdout)["fp"]
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--commit", "--fp", parent_fp, "--session-key", "antigravity:parent-td5", "--state-dir", str(de_state_dir)],
        ).returncode, 0)

        orig_de_files = sorted(str(p.relative_to(de_state_dir)) for p in de_state_dir.rglob("*") if p.is_file())
        orig_de_ledger = (de_state_dir / "executor-dispatcher-state.json").read_bytes()
        if self.log_file.exists():
            self.log_file.unlink()

        for label, pref in prefixes:
            td_card.write_text(_r5_repro("TD5", pref, "✅已收口", "🔵待收口"), encoding="utf-8", newline="\n")
            p_de = self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TD5",
                    "--agent", "antigravity", "--model", "gemini-4-neon",
                    "--rework", "--parent-fp", parent_fp, "--dry-run",
                    "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
                ],
            )
            self.assertEqual(p_de.returncode, 1, msg=f"R5 dispatch {label} must block: {p_de.stdout}\n{p_de.stderr}")
            self.assertIn("[BLOCKED] G2 返修状态门控失败", p_de.stderr)
            self.assertNotIn("DRY_RUN_CONFIRMATION_CREATED", p_de.stdout)
            cur_de_files = sorted(str(p.relative_to(de_state_dir)) for p in de_state_dir.rglob("*") if p.is_file())
            self.assertEqual(cur_de_files, orig_de_files, msg=f"R5 dispatch {label} leaked contract")
            self.assertEqual((de_state_dir / "executor-dispatcher-state.json").read_bytes(), orig_de_ledger)
            self.assertEqual(self.read_mock_calls(), [])

        # 3. trigger_review E2E: closed ✅已收口 + fake fenced 🟡待复核 -> blocked, 0 lock/state, 0 host calls
        tr_state = self.tmp / "tr_r5_bq_state.json"
        tr_locks = self.tmp / "tr_r5_bq_locks"
        tr_card = cards_dir / "TR5E_work.md"
        if self.log_file.exists():
            self.log_file.unlink()

        for label, pref in prefixes:
            tr_card.write_text(_r5_repro("TR5E", pref, "✅已收口", "🟡待复核"), encoding="utf-8", newline="\n")
            p_tr = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TR5E",
                    "--config", str(self.config_path),
                    "--state-path", str(tr_state),
                    "--lock-dir", str(tr_locks),
                    "--mirasim-cmd", str(self.mock_cli),
                    "--skip-check", "--mode", "mcp-lock",
                ],
            )
            self.assertNotEqual(p_tr.returncode, 0, msg=f"R5 trigger {label} must block: {p_tr.stdout}")
            self.assertNotIn("LOCKED_FOR_MCP", p_tr.stdout)
            self.assertFalse(tr_state.exists(), msg=f"R5 trigger {label} created state ledger")
            self.assertFalse(tr_locks.exists() and any(tr_locks.iterdir()), msg=f"R5 trigger {label} created lock")
            self.assertEqual(self.read_mock_calls(), [])

    def test_r6_shared_three_script_lexer_ast_parity_multiline_codespan_empty_list_and_ambiguity(self) -> None:
        de_mod = self.load_module(DISPATCH_SCRIPT, "de_r6_lex_parity")
        tr_mod = self.load_module(TRIGGER_SCRIPT, "tr_r6_lex_parity")
        ms_mod = self.load_module(MANAGE_SESSIONS_SCRIPT, "ms_r6_lex_parity")

        # 1. All 11 shared regexes must match identically across all 3 scripts
        regex_names = (
            "_ATX_HEADING_RE",
            "_THEMATIC_BREAK_RE",
            "_SETEXT_UNDERLINE_RE",
            "_LINK_REF_DEF_RE",
            "_LINK_REF_TITLE_ONLY_RE",
            "_HTML1_OPEN_RE",
            "_HTML3_OPEN_RE",
            "_HTML4_OPEN_RE",
            "_HTML5_OPEN_RE",
            "_EMPTY_LIST_ITEM_RE",
            "_NON_EMPTY_LIST_INTERRUPT_RE",
        )
        for rname in regex_names:
            de_re = getattr(de_mod, rname)
            tr_re = getattr(tr_mod, rname)
            ms_re = getattr(ms_mod, rname)
            self.assertEqual((de_re.pattern, de_re.flags), (tr_re.pattern, tr_re.flags), msg=f"dispatch vs trigger regex {rname}")
            self.assertEqual((de_re.pattern, de_re.flags), (ms_re.pattern, ms_re.flags), msg=f"dispatch vs sessions regex {rname}")

        # 2. AST and source equality for all 5 shared class/function definitions across the 3 scripts
        shared_defs = (
            "_MarkdownCommentFenceAmbiguityError",
            "_has_4_col_indent",
            "_parse_bq_prefix",
            "_has_closing_backticks_in_paragraph",
            "_lex_markdown_lines",
        )
        ast_maps: dict[str, dict[str, tuple[str, str]]] = {}
        for label, path in (
            ("dispatch", DISPATCH_SCRIPT),
            ("trigger", TRIGGER_SCRIPT),
            ("sessions", MANAGE_SESSIONS_SCRIPT),
        ):
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src)
            found: dict[str, tuple[str, str]] = {}
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in shared_defs:
                    seg = ast.get_source_segment(src, node) or ""
                    found[node.name] = (ast.dump(node, include_attributes=False), seg)
            self.assertEqual(set(found.keys()), set(shared_defs), msg=f"{label} missing shared lexer defs")
            ast_maps[label] = found

        for sym in shared_defs:
            self.assertEqual(ast_maps["dispatch"][sym][0], ast_maps["trigger"][sym][0], msg=f"AST mismatch dispatch vs trigger: {sym}")
            self.assertEqual(ast_maps["dispatch"][sym][0], ast_maps["sessions"][sym][0], msg=f"AST mismatch dispatch vs sessions: {sym}")
            self.assertEqual(ast_maps["dispatch"][sym][1], ast_maps["trigger"][sym][1], msg=f"Source mismatch dispatch vs trigger: {sym}")
            self.assertEqual(ast_maps["dispatch"][sym][1], ast_maps["sessions"][sym][1], msg=f"Source mismatch dispatch vs sessions: {sym}")

        def _card_with_prefix(prefix: str, real_status: str = "⏳执行中", fake_status: str = "✅已收口") -> str:
            return (
                "# 任务卡 TR6LEX：词法器 R6 矩阵\n\n"
                f"{prefix}\n\n"
                "## 进度回写\n\n"
                f"- 状态：{real_status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-27）\n\n"
                "~~~text\n"
                "-->\n"
                "## 进度回写\n"
                f"- 状态：{fake_status}\n"
                "~~~\n"
            )

        def _card_real_comment_no_fence(prefix: str) -> str:
            return (
                "# 任务卡 TR6NEG：合法注释对照\n\n"
                f"{prefix}\n"
                "## 进度回写\n"
                "- 状态：✅已收口\n"
                "-->\n\n"
                "## 进度回写\n"
                "- 状态：⏳执行中\n"
            )

        cases: list[tuple[str, str, list[str], list[str]]] = [
            # Multiline inline code span across blockquote lazy continuation + Setext
            ("bq_lazy_multiline_codespan", _card_with_prefix("> `a\nb <!--\n> c`\n> ==="), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("bq_lazy_double_backtick_codespan", _card_with_prefix("> ``a\nb <!--\n> c``\n> ==="), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("top_multiline_codespan", _card_with_prefix("`a\nb <!--\nc`"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            # Empty list item inside nested/top blockquote resets paragraph so next 4-sp line is indented code
            ("nested_bq_empty_list_4sp", _card_with_prefix("> foo\nbar\n> > -\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("bq_empty_list_4sp", _card_with_prefix("> foo\n> -\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("top_empty_list_dash_4sp", _card_with_prefix("foo\n\n-\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("top_empty_list_ordered_4sp", _card_with_prefix("foo\n\n1.\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("nested_multi_empty_list_4sp", _card_with_prefix("> foo\nbar\n> > + *\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            # Negative controls: unclosed backtick does NOT form a code span, so `<!--` IS a real comment (without fences inside)
            ("neg_unclosed_backtick_real_comment", _card_real_comment_no_fence("> `a\nb <!--\n> c"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
            ("neg_nonempty_list_para_4sp_real_comment", _card_real_comment_no_fence("- item\n    <!--"), ["## 进度回写", "- 状态：⏳执行中"], ["- 状态：✅已收口"]),
        ]

        for name, sample, must_contain, must_not_contain in cases:
            expected_len = len(sample.splitlines())
            for keep_fences in (False, True):
                for fail_amb in (False, True):
                    de_lines = de_mod._lex_markdown_lines(sample, keep_fences=keep_fences, fail_on_comment_fence_ambiguity=fail_amb)
                    tr_lines = tr_mod._lex_markdown_lines(sample, keep_fences=keep_fences, fail_on_comment_fence_ambiguity=fail_amb)
                    ms_lines = ms_mod._lex_markdown_lines(sample, keep_fences=keep_fences, fail_on_comment_fence_ambiguity=fail_amb)
                    self.assertEqual(len(de_lines), expected_len, msg=f"{name} keep={keep_fences} amb={fail_amb}")
                    self.assertEqual(de_lines, tr_lines, msg=f"dispatch vs trigger mismatch on {name}")
                    self.assertEqual(de_lines, ms_lines, msg=f"dispatch vs sessions mismatch on {name}")
            vis = "\n".join(de_mod._lex_markdown_lines(sample, keep_fences=False, fail_on_comment_fence_ambiguity=True))
            for tok in must_contain:
                self.assertIn(tok, vis, msg=f"{name}: missing {tok!r}\n{vis}")
            for tok in must_not_contain:
                self.assertNotIn(tok, vis, msg=f"{name}: leaked {tok!r}\n{vis}")

        # 3. Fail-closed cross-fence HTML comment ambiguity unit check across all 3 scripts
        ambiguity_samples = [
            ("cross_backtick_fence", "<!--\n## 进度回写\n- 状态：⏳执行中\n```text\n-->\n## 进度回写\n- 状态：✅已收口\n```\n"),
            ("cross_tilde_fence", "<!--\n## 进度回写\n- 状态：⏳执行中\n~~~text\n-->\n## 进度回写\n- 状态：✅已收口\n~~~\n"),
            ("cross_bq_tilde_fence", "<!--\n> ~~~text\n-->\n"),
            ("cross_list_tilde_fence", "<!--\n- ~~~text\n-->\n"),
            ("same_line_open_and_fence", "<!-- ```text\n-->\n"),
        ]
        for label, amb_sample in ambiguity_samples:
            for mod_name, mod in (("dispatch", de_mod), ("trigger", tr_mod), ("sessions", ms_mod)):
                with self.assertRaises(mod._MarkdownCommentFenceAmbiguityError, msg=f"{mod_name} {label} must raise"):
                    mod._lex_markdown_lines(amb_sample, fail_on_comment_fence_ambiguity=True)
                # Backward-compatible default (fail_on_comment_fence_ambiguity=False) does not raise
                compat_lines = mod._lex_markdown_lines(amb_sample, fail_on_comment_fence_ambiguity=False)
                self.assertEqual(len(compat_lines), len(amb_sample.splitlines()))

    def test_multiline_codespan_empty_list_and_comment_fence_ambiguity_three_script_cli_e2e(self) -> None:
        ws = self.tmp / "ws_lex_e2e"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)

        edge_prefixes = [
            ("bq_lazy_codespan", "> `a\nb <!--\n> c`\n> ==="),
            ("nested_bq_empty_list", "> foo\nbar\n> > -\n    <!--"),
            ("top_empty_list", "foo\n\n-\n    <!--"),
        ]

        def _prefix_card(card_id: str, prefix: str, real_status: str, fake_status: str) -> str:
            return (
                f"# 任务卡 {card_id}：词法边界回归\n\n"
                "> 产物类型：分析建模（须跨模型家族独立复核）\n\n"
                f"{prefix}\n\n"
                "## 进度回写\n\n"
                f"- 状态：{real_status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-27）\n"
                "- 复核方：未开始\n"
                "- 主控：已建卡\n\n"
                "~~~text\n"
                "-->\n"
                "## 进度回写\n"
                f"- 状态：{fake_status}\n"
                "~~~\n\n"
                "## 📋 执行方派发提示词\n\n"
                "```text\n"
                f"执行 {card_id}\n"
                "```\n\n"
                "## 📋 独立复核提示词\n\n"
                "```text\n"
                f"复核 {card_id}\n"
                "```\n"
            )

        def _r6_ambiguity_card(card_id: str, fence_open: str, fence_close: str, real_status: str, fake_status: str) -> str:
            return (
                f"# 任务卡 {card_id}：R6 跨围栏注释歧义\n\n"
                "> 产物类型：分析建模（须跨模型家族独立复核）\n\n"
                "<!--\n"
                "## 进度回写\n\n"
                f"- 状态：{real_status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-27）\n\n"
                f"{fence_open}\n"
                "-->\n"
                "## 进度回写\n\n"
                f"- 状态：{fake_status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-27）\n"
                f"{fence_close}\n\n"
                "## 📋 执行方派发提示词\n\n"
                "```text\n"
                f"执行 {card_id}\n"
                "```\n\n"
                "## 📋 独立复核提示词\n\n"
                "```text\n"
                f"复核 {card_id}\n"
                "```\n"
            )

        ambiguity_fences = [
            ("amb_backtick", "```text", "```"),
            ("amb_tilde", "~~~text", "~~~"),
            ("amb_bq_tilde", "> ~~~text", "> ~~~"),
        ]

        # 1. manage_sessions E2E:
        #    - Lexer edge prefixes on open ⏳执行中 cards -> open_card_active_session, 0 delete
        #    - Cross-fence comment ambiguity cards -> unconfirmable_card_status, 0 delete
        #    - Closed ✅已收口 positive control with edge prefix -> deleted cleanly
        ms_records: dict[str, dict] = {}
        ms_sessions: list[dict] = []
        for idx, (label, pref) in enumerate(edge_prefixes, start=1):
            cid = f"TM6P{idx}"
            (cards_dir / f"{cid}_{label}.md").write_text(
                _prefix_card(cid, pref, "⏳执行中", "✅已收口"), encoding="utf-8", newline="\n"
            )
            ms_records[f"fp_{cid}"] = {"card_id": cid, "workspace": str(ws), "status": "success", "sessionKey": f"kid-{label}"}
            ms_sessions.append({"sessionKey": f"kid-{label}", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"})

        for idx, (label, fopen, fclose) in enumerate(ambiguity_fences, start=1):
            cid = f"TM6A{idx}"
            (cards_dir / f"{cid}_{label}.md").write_text(
                _r6_ambiguity_card(cid, fopen, fclose, "⏳执行中", "✅已收口"), encoding="utf-8", newline="\n"
            )
            ms_records[f"fp_{cid}"] = {"card_id": cid, "workspace": str(ws), "status": "success", "sessionKey": f"kid-{label}"}
            ms_sessions.append({"sessionKey": f"kid-{label}", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"})
        # Obsolete (voided) record bound to an ambiguous card must also fail closed with reason=unconfirmable_card_status
        ms_records["fp_TM6A1_voided"] = {
            "card_id": "TM6A1", "workspace": str(ws), "status": "voided", "sessionKey": "kid-amb-voided",
        }
        ms_sessions.append({"sessionKey": "kid-amb-voided", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"})

        (cards_dir / "TM6OK_closed.md").write_text(
            _prefix_card("TM6OK", edge_prefixes[0][1], "✅已收口", "⏳执行中"), encoding="utf-8", newline="\n"
        )
        ms_records["fp_TM6OK"] = {"card_id": "TM6OK", "workspace": str(ws), "status": "success", "sessionKey": "kid-closed-ok"}
        ms_sessions.append({"sessionKey": "kid-closed-ok", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"})

        (self.state_dir / "executor-dispatcher-state.json").write_text(
            json.dumps({"version": 1, "records": ms_records}, ensure_ascii=False), encoding="utf-8", newline="\n"
        )
        self.set_behavior({"sessions": ms_sessions})
        p_ms = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_ms.returncode, 0, msg=p_ms.stdout + p_ms.stderr)
        dms = json.loads(p_ms.stdout)
        self.assertEqual([e["sessionKey"] for e in dms["executed"]], ["kid-closed-ok"])
        prot = {x["sessionKey"]: x for x in dms["protected"]}
        for label, _ in edge_prefixes:
            self.assertEqual(prot.get(f"kid-{label}", {}).get("reason"), "open_card_active_session", msg=f"manage_sessions {label}: {dms}")
        for idx, (label, _, _) in enumerate(ambiguity_fences, start=1):
            entry = prot.get(f"kid-{label}", {})
            self.assertEqual(entry.get("reason"), "open_card_active_session", msg=f"manage_sessions {label}: {dms}")
            self.assertIn(f"TM6A{idx}(unconfirmable_card_status)", entry.get("detail", ""), msg=f"manage_sessions {label}: {dms}")
        self.assertEqual(prot.get("kid-amb-voided", {}).get("reason"), "unconfirmable_card_status", msg=f"manage_sessions voided amb: {dms}")
        del_keys = [
            c["args"][c["args"].index("--session") + 1]
            for c in self.read_mock_calls()
            if "delete" in c["args"] and "--session" in c["args"]
        ]
        self.assertEqual(del_keys, ["kid-closed-ok"])

        # 2. dispatch_executor E2E: seed committed parent dispatch, then verify lexer edge prefixes & ambiguity attacks all block (0 nonce/0 lock/0 host calls)
        de_state_dir = self.tmp / "de_lex_e2e_state"
        de_state_dir.mkdir(parents=True, exist_ok=True)
        td_card = cards_dir / "TD6_work.md"
        td_card.write_text(make_card_text(card_id="TD6", status="⬜可派"), encoding="utf-8", newline="\n")
        p_init_dry = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD6",
                "--agent", "antigravity", "--model", "gemini-4-neon",
                "--mode", "mcp-lock", "--dry-run",
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_init_dry.returncode, 0, msg=p_init_dry.stdout + p_init_dry.stderr)
        init_nonce = json.loads(p_init_dry.stdout)["nonce"]
        p_init_cf = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD6",
                "--confirm-nonce", init_nonce,
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_init_cf.returncode, 0, msg=p_init_cf.stdout + p_init_cf.stderr)
        parent_fp = json.loads(p_init_cf.stdout)["fp"]
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--commit", "--fp", parent_fp, "--session-key", "antigravity:parent-td6", "--state-dir", str(de_state_dir)],
        ).returncode, 0)

        orig_de_files = sorted(str(p.relative_to(de_state_dir)) for p in de_state_dir.rglob("*") if p.is_file())
        orig_de_ledger = (de_state_dir / "executor-dispatcher-state.json").read_bytes()
        if self.log_file.exists():
            self.log_file.unlink()

        de_attack_cards = [
            (label, _prefix_card("TD6", pref, "✅已收口", "🔵待收口"))
            for label, pref in edge_prefixes
        ] + [
            (label, _r6_ambiguity_card("TD6", fopen, fclose, "✅已收口", "🔵待收口"))
            for label, fopen, fclose in ambiguity_fences
        ]
        for label, card_md in de_attack_cards:
            td_card.write_text(card_md, encoding="utf-8", newline="\n")
            p_de = self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TD6",
                    "--agent", "antigravity", "--model", "gemini-4-neon",
                    "--rework", "--parent-fp", parent_fp, "--dry-run",
                    "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
                ],
            )
            self.assertEqual(p_de.returncode, 1, msg=f"dispatch {label} must block: {p_de.stdout}\n{p_de.stderr}")
            self.assertIn("BLOCKED", p_de.stderr, msg=f"dispatch {label} missing BLOCKED: {p_de.stderr}")
            self.assertNotIn("DRY_RUN_CONFIRMATION_CREATED", p_de.stdout)
            cur_de_files = sorted(str(p.relative_to(de_state_dir)) for p in de_state_dir.rglob("*") if p.is_file())
            self.assertEqual(cur_de_files, orig_de_files, msg=f"dispatch {label} leaked contract/nonce")
            self.assertEqual((de_state_dir / "executor-dispatcher-state.json").read_bytes(), orig_de_ledger)
            self.assertEqual(self.read_mock_calls(), [])

        # Positive control for dispatch_executor with edge prefix and real 🔵待收口
        td_card.write_text(_prefix_card("TD6", edge_prefixes[0][1], "🔵待收口", "✅已收口"), encoding="utf-8", newline="\n")
        p_de_ok = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD6",
                "--agent", "antigravity", "--model", "gemini-4-neon",
                "--rework", "--parent-fp", parent_fp, "--dry-run",
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_de_ok.returncode, 0, msg=p_de_ok.stdout + p_de_ok.stderr)
        self.assertEqual(json.loads(p_de_ok.stdout)["action"], "DRY_RUN_CONFIRMATION_CREATED")

        # 3. trigger_review E2E: lexer edge prefixes & cross-fence ambiguity attacks all block (0 lock/0 state/0 host calls)
        tr_state = self.tmp / "tr_lex_e2e_state.json"
        tr_locks = self.tmp / "tr_lex_e2e_locks"
        tr_card = cards_dir / "TR6E_work.md"
        if self.log_file.exists():
            self.log_file.unlink()

        tr_attack_cards = [
            (label, _prefix_card("TR6E", pref, "✅已收口", "🟡待复核"), False)
            for label, pref in edge_prefixes
        ] + [
            (label, _r6_ambiguity_card("TR6E", fopen, fclose, "✅已收口", "🟡待复核"), True)
            for label, fopen, fclose in ambiguity_fences
        ]
        for label, card_md, is_amb in tr_attack_cards:
            tr_card.write_text(card_md, encoding="utf-8", newline="\n")
            p_tr = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TR6E",
                    "--config", str(self.config_path),
                    "--state-path", str(tr_state),
                    "--lock-dir", str(tr_locks),
                    "--mirasim-cmd", str(self.mock_cli),
                    "--skip-check", "--mode", "mcp-lock",
                ],
            )
            self.assertNotEqual(p_tr.returncode, 0, msg=f"trigger {label} must block: {p_tr.stdout}\n{p_tr.stderr}")
            self.assertIn("BLOCKED", p_tr.stderr, msg=f"trigger {label} missing BLOCKED: {p_tr.stderr}")
            if is_amb:
                self.assertIn("独立复核", p_tr.stderr, msg=f"trigger {label} missing 独立复核: {p_tr.stderr}")
            self.assertNotIn("LOCKED_FOR_MCP", p_tr.stdout)
            self.assertFalse(tr_state.exists(), msg=f"trigger {label} created state ledger")
            self.assertFalse(tr_locks.exists() and any(tr_locks.iterdir()), msg=f"trigger {label} created lock")
            self.assertEqual(self.read_mock_calls(), [])

        # Positive control for trigger_review with edge prefix and real 🟡待复核
        tr_card.write_text(_prefix_card("TR6E", edge_prefixes[1][1], "🟡待复核", "✅已收口"), encoding="utf-8", newline="\n")
        p_tr_ok = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR6E",
                "--config", str(self.config_path),
                "--state-path", str(tr_state),
                "--lock-dir", str(tr_locks),
                "--mirasim-cmd", str(self.mock_cli),
                "--skip-check", "--mode", "mcp-lock",
            ],
        )
        self.assertEqual(p_tr_ok.returncode, 0, msg=p_tr_ok.stdout + p_tr_ok.stderr)
        self.assertEqual(json.loads(p_tr_ok.stdout)["action"], "LOCKED_FOR_MCP")

    def test_r7_unified_progress_heading_ast_parity_and_indented_emphasized_duplicate_three_script_e2e(self) -> None:
        de_mod = self.load_module(DISPATCH_SCRIPT, "de_r7_head_parity")
        tr_mod = self.load_module(TRIGGER_SCRIPT, "tr_r7_head_parity")
        ms_mod = self.load_module(MANAGE_SESSIONS_SCRIPT, "ms_r7_head_parity")

        # 1. Shared heading regex & all 5 shared heading/section helpers must be 100% AST & source identical across all 3 scripts
        for mod_label, mod in (("trigger", tr_mod), ("sessions", ms_mod)):
            self.assertEqual(
                (de_mod._PROGRESS_HEADING_TITLE_RE.pattern, de_mod._PROGRESS_HEADING_TITLE_RE.flags),
                (mod._PROGRESS_HEADING_TITLE_RE.pattern, mod._PROGRESS_HEADING_TITLE_RE.flags),
                msg=f"dispatch vs {mod_label} _PROGRESS_HEADING_TITLE_RE mismatch",
            )

        shared_heading_defs = (
            "_normalize_heading_title",
            "_parse_atx_heading",
            "_is_progress_heading_title",
            "_scan_visible_headings",
            "_locate_unique_progress_section",
        )
        ast_maps: dict[str, dict[str, tuple[str, str]]] = {}
        for label, path in (
            ("dispatch", DISPATCH_SCRIPT),
            ("trigger", TRIGGER_SCRIPT),
            ("sessions", MANAGE_SESSIONS_SCRIPT),
        ):
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src)
            found: dict[str, tuple[str, str]] = {}
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name in shared_heading_defs:
                    seg = ast.get_source_segment(src, node) or ""
                    found[node.name] = (ast.dump(node, include_attributes=False), seg)
            self.assertEqual(set(found.keys()), set(shared_heading_defs), msg=f"{label} missing shared heading defs")
            ast_maps[label] = found

        for sym in shared_heading_defs:
            self.assertEqual(ast_maps["dispatch"][sym][0], ast_maps["trigger"][sym][0], msg=f"AST mismatch dispatch vs trigger: {sym}")
            self.assertEqual(ast_maps["dispatch"][sym][0], ast_maps["sessions"][sym][0], msg=f"AST mismatch dispatch vs sessions: {sym}")
            self.assertEqual(ast_maps["dispatch"][sym][1], ast_maps["trigger"][sym][1], msg=f"Source mismatch dispatch vs trigger: {sym}")
            self.assertEqual(ast_maps["dispatch"][sym][1], ast_maps["sessions"][sym][1], msg=f"Source mismatch dispatch vs sessions: {sym}")

        # 2. Unit parity matrix across all 3 scripts for duplicate headings, section termination, and valid single headings
        unit_samples: list[tuple[str, str, str]] = [
            ("dup_bold", "## **进度回写**\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_italic_star", "## *进度回写*\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_bold_underscore", "## __进度回写__\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_italic_underscore", "## _进度回写_\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_backtick", "## `进度回写`\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_bold_prefix_suffix", "## **进度回写**（旧）\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_indent1", " ## 进度回写\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_indent2", "  ## 进度回写\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_indent3", "   ## 进度回写\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_indent_bold", "  ## **进度回写**\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_level4", "## 进度回写\n- 状态：⏳执行中\n\n## 示例\n#### 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_level1", "# 进度回写\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_setext", "进度回写\n--------\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("dup_bold_setext", "**进度回写**\n--------\n- 状态：⏳执行中\n\n## 进度回写\n- 状态：✅已收口\n", "duplicate"),
            ("ok_single_bold", "## **进度回写**\n- 状态：✅已收口\n\n   ## 其他章节\n- 状态：⏳执行中\n", "ok"),
            ("ok_single_indent3", "   ## 进度回写\n- 状态：✅已收口\n\n##\n- 状态：⏳执行中\n", "ok"),
            ("ok_single_setext_term", "## 进度回写\n- 状态：✅已收口\n\n其他章节\n--------\n- 状态：⏳执行中\n", "ok"),
        ]
        for label, md, expected_code in unit_samples:
            res_de = de_mod._locate_unique_progress_section(de_mod._lex_markdown_lines(md, keep_fences=False, fail_on_comment_fence_ambiguity=True))
            res_tr = tr_mod._locate_unique_progress_section(tr_mod._lex_markdown_lines(md, keep_fences=False, fail_on_comment_fence_ambiguity=True))
            res_ms = ms_mod._locate_unique_progress_section(ms_mod._lex_markdown_lines(md, keep_fences=False, fail_on_comment_fence_ambiguity=True))
            self.assertEqual(res_de, res_tr, msg=f"dispatch vs trigger mismatch on {label}")
            self.assertEqual(res_de, res_ms, msg=f"dispatch vs sessions mismatch on {label}")
            self.assertEqual(res_de[0], expected_code, msg=f"{label}: got {res_de}")
            if expected_code == "ok":
                joined = "\n".join(res_de[1])
                self.assertIn("- 状态：✅已收口", joined, msg=f"{label} missing real status")
                self.assertNotIn("- 状态：⏳执行中", joined, msg=f"{label} failed to terminate at next heading")

        # 3. Full 3-script CLI E2E matrix (bold/indent/Setext duplicate heading cases + positive controls)
        ws = self.tmp / "ws_r7_e2e"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)

        dup_first_headings: list[tuple[str, str]] = [
            ("bold", "## **进度回写**"),
            ("italic_star", "## *进度回写*"),
            ("bold_underscore", "## __进度回写__"),
            ("italic_underscore", "## _进度回写_"),
            ("backtick", "## `进度回写`"),
            ("bold_with_suffix", "## **进度回写**（执行方只改此节）"),
            ("indent1", " ## 进度回写"),
            ("indent2", "  ## 进度回写"),
            ("indent3", "   ## 进度回写"),
            ("indent2_bold", "  ## **进度回写**"),
            ("setext", "进度回写\n--------"),
        ]

        def _dup_card(card_id: str, first_heading: str, first_status: str, second_status: str) -> str:
            return (
                f"# 任务卡 {card_id}：R7 进度标题重复矩阵\n\n"
                "> 产物类型：分析建模（须跨模型家族独立复核）\n\n"
                f"{first_heading}\n\n"
                f"- 状态：{first_status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-28）\n"
                "- 复核方：未开始\n"
                "- 主控：已建卡\n\n"
                "## 进度回写\n\n"
                f"- 状态：{second_status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-28）\n\n"
                "## 📋 执行方派发提示词\n\n"
                "```text\n"
                f"执行 {card_id}\n"
                "```\n\n"
                "## 📋 独立复核提示词\n\n"
                "```text\n"
                f"复核 {card_id}\n"
                "```\n"
            )

        def _single_card(card_id: str, heading: str, status: str, next_heading: str = "   ## 其他说明", next_status: str = "⏳执行中") -> str:
            return (
                f"# 任务卡 {card_id}：R7 单标题正向对照\n\n"
                "> 产物类型：分析建模（须跨模型家族独立复核）\n\n"
                f"{heading}\n\n"
                f"- 状态：{status}\n"
                "- 执行方：已完成（工具：Antigravity CLI｜模型：Gemini 4 Neon｜家族：【Google】｜日期：2026-12-28）\n"
                "- 复核方：未开始\n"
                "- 主控：已建卡\n\n"
                f"{next_heading}\n\n"
                f"- 状态：{next_status}\n\n"
                "## 📋 执行方派发提示词\n\n"
                "```text\n"
                f"执行 {card_id}\n"
                "```\n\n"
                "## 📋 独立复核提示词\n\n"
                "```text\n"
                f"复核 {card_id}\n"
                "```\n"
            )

        # 3a. manage_sessions E2E: all 11 duplicate heading variants (⏳ + ✅) -> protected, 0 delete; 2 positive single-heading closed cards -> deleted
        ms_records: dict[str, dict] = {}
        ms_sessions: list[dict] = []
        for idx, (label, h1) in enumerate(dup_first_headings, start=1):
            cid = f"TM7D{idx}"
            (cards_dir / f"{cid}_{label}.md").write_text(
                _dup_card(cid, h1, "⏳执行中", "✅已收口"), encoding="utf-8", newline="\n"
            )
            ms_records[f"fp_{cid}"] = {"card_id": cid, "workspace": str(ws), "status": "success", "sessionKey": f"kid-dup-{label}"}
            ms_sessions.append({"sessionKey": f"kid-dup-{label}", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"})

        (cards_dir / "TM7OK1_bold_closed.md").write_text(
            _single_card("TM7OK1", "## **进度回写**", "✅已收口", "   ## 其他说明", "⏳执行中"), encoding="utf-8", newline="\n"
        )
        ms_records["fp_TM7OK1"] = {"card_id": "TM7OK1", "workspace": str(ws), "status": "success", "sessionKey": "kid-ok-bold"}
        ms_sessions.append({"sessionKey": "kid-ok-bold", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"})

        (cards_dir / "TM7OK2_indent_closed.md").write_text(
            _single_card("TM7OK2", "   ## 进度回写", "✅已收口", "##", "⏳执行中"), encoding="utf-8", newline="\n"
        )
        ms_records["fp_TM7OK2"] = {"card_id": "TM7OK2", "workspace": str(ws), "status": "success", "sessionKey": "kid-ok-indent"}
        ms_sessions.append({"sessionKey": "kid-ok-indent", "workdir": str(ws), "phase": "completed", "spawnedFrom": "coord"})

        (self.state_dir / "executor-dispatcher-state.json").write_text(
            json.dumps({"version": 1, "records": ms_records}, ensure_ascii=False), encoding="utf-8", newline="\n"
        )
        self.set_behavior({"sessions": ms_sessions})
        p_ms = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--apply", "--purge-native",
                "--state-dir", str(self.state_dir), "--mirasim-bin", str(self.mock_cli),
            ],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_ms.returncode, 0, msg=p_ms.stdout + p_ms.stderr)
        dms = json.loads(p_ms.stdout)
        self.assertEqual(sorted(e["sessionKey"] for e in dms["executed"]), ["kid-ok-bold", "kid-ok-indent"])
        prot = {x["sessionKey"]: x for x in dms["protected"]}
        for idx, (label, _) in enumerate(dup_first_headings, start=1):
            entry = prot.get(f"kid-dup-{label}", {})
            self.assertEqual(entry.get("reason"), "open_card_active_session", msg=f"R7 manage_sessions {label}: {dms}")
            self.assertIn(f"TM7D{idx}(unconfirmable_card_status)", entry.get("detail", ""), msg=f"R7 manage_sessions {label}: {dms}")
        del_keys = sorted(
            c["args"][c["args"].index("--session") + 1]
            for c in self.read_mock_calls()
            if "delete" in c["args"] and "--session" in c["args"]
        )
        self.assertEqual(del_keys, ["kid-ok-bold", "kid-ok-indent"])

        # 3b. dispatch_executor E2E: all 11 duplicate heading variants (✅ + 🔵) -> blocked, 0 nonce/0 contract/0 host calls
        de_state_dir = self.tmp / "de_r7_e2e_state"
        de_state_dir.mkdir(parents=True, exist_ok=True)
        td_card = cards_dir / "TD7_work.md"
        td_card.write_text(make_card_text(card_id="TD7", status="⬜可派"), encoding="utf-8", newline="\n")
        p_init_dry = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD7",
                "--agent", "antigravity", "--model", "gemini-4-neon",
                "--mode", "mcp-lock", "--dry-run",
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_init_dry.returncode, 0, msg=p_init_dry.stdout + p_init_dry.stderr)
        init_nonce = json.loads(p_init_dry.stdout)["nonce"]
        p_init_cf = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD7",
                "--confirm-nonce", init_nonce,
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_init_cf.returncode, 0, msg=p_init_cf.stdout + p_init_cf.stderr)
        parent_fp = json.loads(p_init_cf.stdout)["fp"]
        self.assertEqual(self.run_script(
            DISPATCH_SCRIPT,
            ["--commit", "--fp", parent_fp, "--session-key", "antigravity:parent-td7", "--state-dir", str(de_state_dir)],
        ).returncode, 0)

        orig_de_files = sorted(str(p.relative_to(de_state_dir)) for p in de_state_dir.rglob("*") if p.is_file())
        orig_de_ledger = (de_state_dir / "executor-dispatcher-state.json").read_bytes()
        if self.log_file.exists():
            self.log_file.unlink()

        for label, h1 in dup_first_headings:
            td_card.write_text(_dup_card("TD7", h1, "✅已收口", "🔵待收口"), encoding="utf-8", newline="\n")
            p_de = self.run_script(
                DISPATCH_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TD7",
                    "--agent", "antigravity", "--model", "gemini-4-neon",
                    "--rework", "--parent-fp", parent_fp, "--dry-run",
                    "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
                ],
            )
            self.assertEqual(p_de.returncode, 1, msg=f"R7 dispatch {label} must block: {p_de.stdout}\n{p_de.stderr}")
            self.assertIn("二义性", p_de.stderr, msg=f"R7 dispatch {label} missing ambiguity msg: {p_de.stderr}")
            self.assertNotIn("DRY_RUN_CONFIRMATION_CREATED", p_de.stdout)
            cur_de_files = sorted(str(p.relative_to(de_state_dir)) for p in de_state_dir.rglob("*") if p.is_file())
            self.assertEqual(cur_de_files, orig_de_files, msg=f"R7 dispatch {label} leaked confirmation file")
            self.assertEqual((de_state_dir / "executor-dispatcher-state.json").read_bytes(), orig_de_ledger)
            self.assertEqual(self.read_mock_calls(), [])

        # Positive control for dispatch_executor with indented emphasized single heading
        td_card.write_text(_single_card("TD7", "  ## **进度回写**", "🔵待收口", "   ## 其他说明", "✅已收口"), encoding="utf-8", newline="\n")
        p_de_ok = self.run_script(
            DISPATCH_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TD7",
                "--agent", "antigravity", "--model", "gemini-4-neon",
                "--rework", "--parent-fp", parent_fp, "--dry-run",
                "--state-dir", str(de_state_dir), "--mirasim-cmd", str(self.mock_cli),
            ],
        )
        self.assertEqual(p_de_ok.returncode, 0, msg=p_de_ok.stdout + p_de_ok.stderr)
        self.assertEqual(json.loads(p_de_ok.stdout)["action"], "DRY_RUN_CONFIRMATION_CREATED")

        # 3c. trigger_review E2E: all 11 duplicate heading variants (✅ + 🟡) -> blocked, 0 lock/0 ledger/0 host calls
        tr_state = self.tmp / "tr_r7_e2e_state.json"
        tr_locks = self.tmp / "tr_r7_e2e_locks"
        tr_card = cards_dir / "TR7E_work.md"
        if self.log_file.exists():
            self.log_file.unlink()

        for label, h1 in dup_first_headings:
            tr_card.write_text(_dup_card("TR7E", h1, "✅已收口", "🟡待复核"), encoding="utf-8", newline="\n")
            p_tr = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "TR7E",
                    "--config", str(self.config_path),
                    "--state-path", str(tr_state),
                    "--lock-dir", str(tr_locks),
                    "--mirasim-cmd", str(self.mock_cli),
                    "--skip-check", "--mode", "mcp-lock",
                ],
            )
            self.assertNotEqual(p_tr.returncode, 0, msg=f"R7 trigger {label} must block: {p_tr.stdout}\n{p_tr.stderr}")
            self.assertIn("二义性", p_tr.stderr, msg=f"R7 trigger {label} missing ambiguity msg: {p_tr.stderr}")
            self.assertNotIn("LOCKED_FOR_MCP", p_tr.stdout)
            self.assertFalse(tr_state.exists(), msg=f"R7 trigger {label} created state ledger")
            self.assertFalse(tr_locks.exists() and any(tr_locks.iterdir()), msg=f"R7 trigger {label} created lock")
            self.assertEqual(self.read_mock_calls(), [])

        # Positive control for trigger_review with indented emphasized single heading
        tr_card.write_text(_single_card("TR7E", "  ## **进度回写**", "🟡待复核", "   ## 其他说明", "✅已收口"), encoding="utf-8", newline="\n")
        p_tr_ok = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "TR7E",
                "--config", str(self.config_path),
                "--state-path", str(tr_state),
                "--lock-dir", str(tr_locks),
                "--mirasim-cmd", str(self.mock_cli),
                "--skip-check", "--mode", "mcp-lock",
            ],
        )
        self.assertEqual(p_tr_ok.returncode, 0, msg=p_tr_ok.stdout + p_tr_ok.stderr)
        self.assertEqual(json.loads(p_tr_ok.stdout)["action"], "LOCKED_FOR_MCP")

    def test_manage_sessions_phase_omitted_terminal_runstate_and_spawned_from(self) -> None:
        """Modern Mirasim `sessions --full` omits `phase` for finished sessions while setting `runState`
        to completed/incomplete/failed, and also provides `spawned.from`. Verify positive handling AND
        fail-closed rejection of non-terminal/conflicting/malformed runState, phase, and parent refs."""
        import importlib.util
        import typing

        spec = importlib.util.spec_from_file_location("manage_sessions_mod", str(MANAGE_SESSIONS_SCRIPT))
        assert spec and spec.loader
        ms_mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = ms_mod
        try:
            spec.loader.exec_module(ms_mod)
            # Ensure ALL module-level functions & classes resolve runtime type hints cleanly
            import inspect
            checked_targets = 0
            for _, obj in inspect.getmembers(ms_mod):
                if getattr(obj, "__module__", None) != ms_mod.__name__:
                    continue
                if inspect.isfunction(obj):
                    typing.get_type_hints(obj)
                    checked_targets += 1
                elif inspect.isclass(obj):
                    typing.get_type_hints(obj)
                    checked_targets += 1
            self.assertGreaterEqual(checked_targets, 25)
            # Unit matrix: terminal phases x legacy empty/null/blank vs non-string runState + settled/spawned fail-closed
            for term_p in ("completed", "incomplete", "failed"):
                for ok_rs in (None, "", "   "):
                    ok, reason, _ = ms_mod.check_terminal_state({"phase": term_p, "runState": ok_rs})
                    self.assertTrue(ok, msg=f"phase={term_p} runState={ok_rs!r} should pass: {reason}")
                for bad_rs in (0, False, 123, ["completed"], {"s": "completed"}):
                    ok, reason, _ = ms_mod.check_terminal_state({"phase": term_p, "runState": bad_rs})
                    self.assertFalse(ok, msg=f"phase={term_p} runState={bad_rs!r} must block")
                    self.assertEqual(reason, "non_terminal_run_state")
            for bad_settled in (False, 0, 1, "false", "true", []):
                ok, reason, _ = ms_mod.check_terminal_state({"phase": "completed", "settled": bad_settled})
                self.assertFalse(ok, msg=f"settled={bad_settled!r} must fail-closed")
                self.assertEqual(reason, "unsettled_session")
            # Malformed spawnedFrom / spawned / spawned.from fail-closed while preserving valid parent protection
            p_res, p_refs, p_err = ms_mod._extract_spawned_from_info({"spawnedFrom": 123, "spawned": {"from": "P2"}})
            self.assertEqual(p_res, "")
            self.assertEqual(p_refs, ["P2"])
            self.assertIsNotNone(p_err)
            p_res2, p_refs2, p_err2 = ms_mod._extract_spawned_from_info({"spawnedFrom": "P1", "spawned": "bad"})
            self.assertEqual(p_res2, "")
            self.assertEqual(p_refs2, ["P1"])
            self.assertIsNotNone(p_err2)
            p_res3, p_refs3, p_err3 = ms_mod._extract_spawned_from_info({"spawnedFrom": "P1", "spawned": {"from": 456}})
            self.assertEqual(p_res3, "")
            self.assertEqual(p_refs3, ["P1"])
            self.assertIsNotNone(p_err3)
        finally:
            sys.modules.pop(spec.name, None)

        ws = self.tmp / "ws_phase_omitted"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)
        (cards_dir / "T6_closed.md").write_text(
            "# T6 闭环测试\n\n## 进度回写\n\n- 状态：✅已收口\n",
            encoding="utf-8",
            newline="\n",
        )
        (cards_dir / "T7_open.md").write_text(
            "# T7 复核中\n\n## 进度回写\n\n- 状态：🟡待复核\n",
            encoding="utf-8",
            newline="\n",
        )

        # Register all test child sessions in dispatch ledger under T6 (closed) and T7 (open)
        t6_keys = [
            "antigravity:t6-completed-no-phase",
            "minimax:t6-incomplete-no-phase",
            "antigravity:t6-failed-null-phase",
            "antigravity:t6-nested-spawned-only",
            "antigravity:t6-both-terminal",
            "antigravity:t6-legacy-completed-empty-runstate",
            "antigravity:t6-running-no-phase",
            "antigravity:t6-idle-no-phase",
            "antigravity:t6-blank-runstate-no-phase",
            "antigravity:t6-missing-both",
            "antigravity:t6-nonstring-runstate",
            "antigravity:t6-conflict-phase-runstate",
            "antigravity:t6-explicit-blank-phase",
            "antigravity:t6-explicit-nonterm-phase",
            "antigravity:t6-unsettled-completed",
            "antigravity:t6-interactions-completed",
            "antigravity:t6-spawned-conflict",
            "antigravity:t6-nested-parent-target",
        ]
        disp_records = {}
        for idx, sk in enumerate(t6_keys):
            disp_records[f"fp-t6-{idx}"] = {
                "card_id": "T6",
                "workspace": str(ws),
                "status": "success",
                "session_key": sk,
                "client_ref": f"ref-t6-{idx}",
            }
        disp_records["fp-t7-0"] = {
            "card_id": "T7",
            "workspace": str(ws),
            "status": "success",
            "session_key": "dsh:t7-completed-no-phase",
            "client_ref": "ref-t7-0",
        }
        state_dir = self.tmp / "ms_phase_state"
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "executor-dispatcher-state.json").write_text(
            json.dumps({"records": disp_records}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # Mock live sessions matching real Mirasim `sessions --full` schema
        live_sessions = [
            {"sessionKey": "antigravity:coord-top", "workdir": str(ws), "runState": "running", "phase": "streaming"},
            # Nested parent must be protected because t6-nested-spawned-only references it via spawned.from
            {"sessionKey": "antigravity:t6-nested-parent-target", "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            # 5 positive T6 candidates
            {"sessionKey": "antigravity:t6-completed-no-phase", "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top", "spawned": {"from": "antigravity:coord-top"}},
            {"sessionKey": "minimax:t6-incomplete-no-phase", "workdir": str(ws), "runState": "incomplete", "spawnedFrom": "antigravity:coord-top", "spawned": {"from": "antigravity:coord-top"}},
            {"sessionKey": "antigravity:t6-failed-null-phase", "workdir": str(ws), "runState": "failed", "phase": None, "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-nested-spawned-only", "workdir": str(ws), "runState": "completed", "spawned": {"from": "antigravity:t6-nested-parent-target"}},
            {"sessionKey": "antigravity:t6-both-terminal", "workdir": str(ws), "runState": "completed", "phase": "completed", "spawnedFrom": "antigravity:coord-top"},
            # Legacy compatibility: explicit terminal phase + empty runState string -> allowed
            {"sessionKey": "antigravity:t6-legacy-completed-empty-runstate", "workdir": str(ws), "runState": "", "phase": "completed", "spawnedFrom": "antigravity:coord-top"},
            # Open T7 card with omitted phase -> still protected by Guardrail 3
            {"sessionKey": "dsh:t7-completed-no-phase", "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            # Negative / fail-closed T6 cases
            {"sessionKey": "antigravity:t6-running-no-phase", "workdir": str(ws), "runState": "running", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-idle-no-phase", "workdir": str(ws), "runState": "idle", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-blank-runstate-no-phase", "workdir": str(ws), "runState": "   ", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-missing-both", "workdir": str(ws), "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-nonstring-runstate", "workdir": str(ws), "runState": 123, "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-conflict-phase-runstate", "workdir": str(ws), "phase": "completed", "runState": "paused", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-explicit-blank-phase", "workdir": str(ws), "phase": "", "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-explicit-nonterm-phase", "workdir": str(ws), "phase": "idle", "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-unsettled-completed", "workdir": str(ws), "runState": "completed", "settled": False, "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-interactions-completed", "workdir": str(ws), "runState": "completed", "interactions": [{"id": "i1"}], "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t6-spawned-conflict", "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top", "spawned": {"from": "antigravity:other-parent"}},
        ]
        self.set_behavior({"sessions": live_sessions})

        # Dry-run first
        p_dry = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T6",
                "--state-dir", str(state_dir),
                "--mirasim-bin", str(self.mock_cli),
            ],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_dry.returncode, 0, msg=p_dry.stdout + p_dry.stderr)
        res_dry = json.loads(p_dry.stdout)
        expected_cands = {
            "antigravity:t6-completed-no-phase",
            "minimax:t6-incomplete-no-phase",
            "antigravity:t6-failed-null-phase",
            "antigravity:t6-nested-spawned-only",
            "antigravity:t6-both-terminal",
            "antigravity:t6-legacy-completed-empty-runstate",
        }
        got_cands = {c["sessionKey"] for c in res_dry["candidates"]}
        self.assertEqual(got_cands, expected_cands, msg=json.dumps(res_dry, ensure_ascii=False, indent=2))

        prot = {p["sessionKey"]: p["reason"] for p in res_dry["protected"]}
        self.assertEqual(prot.get("antigravity:t6-nested-parent-target"), "is_parent_session")
        self.assertEqual(prot.get("antigravity:t6-running-no-phase"), "active_run_state")
        self.assertEqual(prot.get("antigravity:t6-idle-no-phase"), "non_terminal_run_state")
        self.assertEqual(prot.get("antigravity:t6-blank-runstate-no-phase"), "non_terminal_phase")
        self.assertEqual(prot.get("antigravity:t6-missing-both"), "non_terminal_phase")
        self.assertEqual(prot.get("antigravity:t6-nonstring-runstate"), "non_terminal_run_state")
        self.assertEqual(prot.get("antigravity:t6-conflict-phase-runstate"), "non_terminal_run_state")
        self.assertEqual(prot.get("antigravity:t6-explicit-blank-phase"), "non_terminal_phase")
        self.assertEqual(prot.get("antigravity:t6-explicit-nonterm-phase"), "non_terminal_phase")
        self.assertEqual(prot.get("antigravity:t6-unsettled-completed"), "unsettled_session")
        self.assertEqual(prot.get("antigravity:t6-interactions-completed"), "pending_interactions")
        self.assertEqual(prot.get("antigravity:t6-spawned-conflict"), "spawned_from_conflict")
        self.assertIn(prot.get("dsh:t7-completed-no-phase"), ("card_filter_mismatch", "open_card_active_session"))
        # Protected items include raw JSON runState audit field across all guardrails (including parent & non-string values)
        prot_items = {p["sessionKey"]: p for p in res_dry["protected"]}
        self.assertEqual(prot_items["antigravity:t6-running-no-phase"].get("runState"), "running")
        self.assertEqual(prot_items["antigravity:t6-idle-no-phase"].get("runState"), "idle")
        self.assertEqual(prot_items["antigravity:t6-nested-parent-target"].get("runState"), "completed")
        self.assertEqual(prot_items["antigravity:t6-nonstring-runstate"].get("runState"), 123)
        self.assertIsInstance(prot_items["antigravity:t6-nonstring-runstate"].get("runState"), int)

        # Apply mode deletes strictly the 6 expected candidates
        p_app = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T6", "--apply",
                "--state-dir", str(state_dir),
                "--mirasim-bin", str(self.mock_cli),
            ],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_app.returncode, 0, msg=p_app.stdout + p_app.stderr)
        res_app = json.loads(p_app.stdout)
        self.assertEqual(res_app["summary"]["executed"], 6)
        self.assertEqual(res_app["summary"]["errors"], 0)
        self.assertEqual({e["sessionKey"] for e in res_app["executed"]}, expected_cands)

    def test_manage_sessions_timeout_managed_source_and_concurrent_delete_info(self) -> None:
        """Verify anti-20s-timeout protections, concurrent read-only delete-info speedup,
        and fail-closed hardening regressions:
        - Default `--source all` protects cross-source parent references; explicit `--source managed`
          passes `--source managed` without fuzzy auto-fallback.
        - Pre-apply live re-verification defeats TOCTOU changes during concurrent delete-info.
        - `allow_abbrev=False` blocks `--ap` / `--purge-n`.
        - Strict JSON duplicate-key & error-envelope rejection, exact raw sessionKey validation,
          non-boolean running/streaming/settled fail-closed, NUL path rejection, exact raw_sessions
          ordering, thread-pool dispatch failure audit, and Windows `.cmd` process-tree timeout kill.
        """
        ws = self.tmp / "ws_ms_perf"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True)
        card_t9 = cards_dir / "T9_closed.md"
        card_t9.write_text(
            "# T9 提速测试\n\n## 进度回写\n\n- 状态：✅已收口\n",
            encoding="utf-8",
            newline="\n",
        )
        state_dir = self.tmp / "ms_perf_state"
        state_dir.mkdir(parents=True, exist_ok=True)

        # 1. Fail-closed CLI validation on invalid --timeout / --list-timeout / --workers & abbreviations (0 host calls)
        for bad_args, exp_stage in (
            (["--timeout", "0"], "validate_args"),
            (["--timeout", "-5"], "validate_args"),
            (["--timeout", "601"], "validate_args"),
            (["--list-timeout", "0"], "validate_args"),
            (["--list-timeout", "601"], "validate_args"),
            (["--workers", "0"], "validate_args"),
            (["--workers", "17"], "validate_args"),
            (["--ap"], "parse_args"),
            (["--app"], "parse_args"),
            (["--apply", "--purge-n"], "parse_args"),
        ):
            if self.log_file.exists():
                self.log_file.unlink()
            p_bad = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli), *bad_args],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_bad.returncode, 2, msg=f"bad_args={bad_args}: {p_bad.stdout}\n{p_bad.stderr}")
            d_bad = json.loads(p_bad.stdout)
            self.assertFalse(d_bad["ok"])
            self.assertIn("source", d_bad, msg=f"early exit must include top-level source: {d_bad}")
            self.assertEqual(d_bad["errors"][0]["stage"], exp_stage)
            self.assertEqual(self.read_mock_calls(), [], msg=f"bad_args={bad_args} must make 0 host calls")

        # 2. Default `--source all` protects managed P referenced by native child N; explicit `--source managed` filters
        cand_keys = [f"antigravity:t9-c{i}" for i in range(6)]
        extra_keys = [
            "antigravity:t9-wt", "antigravity:t9-mal-sp", "antigravity:t9-bad-settled",
            "antigravity:t9-bad-run", "antigravity:t9-bad-stream", "antigravity:t9-cross-parent",
            "P", "--remove-worktree",
        ]
        disp_records = {
            f"fp-{k}": {"card_id": "T9", "workspace": str(ws), "status": "success", "session_key": k}
            for k in [*cand_keys, *extra_keys]
        }
        disp_records["fp-cref-opt"] = {
            "card_id": "T9", "workspace": str(ws), "status": "success", "client_ref": "cref-opt-key",
        }
        (state_dir / "executor-dispatcher-state.json").write_text(
            json.dumps({"records": disp_records}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        live_sessions = [
            {"sessionKey": "antigravity:coord-top", "workdir": str(ws), "runState": "running"},
            {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t9-wt", "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": cand_keys[1], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t9-mal-sp", "workdir": str(ws), "runState": "completed", "spawnedFrom": 999, "spawned": {"from": "antigravity:coord-top"}},
            {"sessionKey": cand_keys[2], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t9-bad-settled", "workdir": str(ws), "runState": "completed", "settled": 0, "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t9-bad-run", "workdir": str(ws), "runState": "completed", "running": {}, "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t9-bad-stream", "workdir": str(ws), "runState": "completed", "streaming": [], "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "antigravity:t9-cross-parent", "workdir": str(ws), "runState": "completed", "source": "managed", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "claude:native-child", "workdir": str(ws), "runState": "running", "source": "native", "spawnedFrom": "antigravity:t9-cross-parent"},
            {"sessionKey": " P ", "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": "--remove-worktree", "workdir": str(ws), "runState": "completed", "clientRef": "cref-opt-key", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": cand_keys[3], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": cand_keys[4], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            {"sessionKey": cand_keys[5], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
        ]

        if self.log_file.exists():
            self.log_file.unlink()
        self.set_behavior({"sessions": live_sessions, "worktree_map": {"antigravity:t9-wt": "/tmp/wt9"}})
        p_def = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            ["--workspace", str(ws), "--card", "T9", "--workers", "1", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_def.returncode, 0, msg=p_def.stdout + p_def.stderr)
        d_serial = json.loads(p_def.stdout)
        self.assertEqual(d_serial["source"], "all")
        sess_calls = [c["args"] for c in self.read_mock_calls() if "sessions" in c["args"]]
        self.assertEqual(len(sess_calls), 1)
        self.assertNotIn("--source", sess_calls[0])
        self.assertEqual([c["sessionKey"] for c in d_serial["candidates"]], cand_keys)
        prot_map = {p["sessionKey"]: p["reason"] for p in d_serial["protected"]}
        self.assertEqual(prot_map["antigravity:t9-wt"], "has_worktree")
        self.assertEqual(prot_map["antigravity:t9-mal-sp"], "spawned_from_conflict")
        self.assertEqual(prot_map["antigravity:t9-bad-settled"], "unsettled_session")
        self.assertEqual(prot_map["antigravity:t9-bad-run"], "active_session")
        self.assertEqual(prot_map["antigravity:t9-bad-stream"], "active_session")
        self.assertEqual(prot_map["antigravity:t9-cross-parent"], "is_parent_session")
        self.assertEqual(prot_map[" P "], "malformed_session_entry")
        self.assertEqual(prot_map["--remove-worktree"], "malformed_session_entry")

        # Explicit `--source managed` passes `--source managed` and does NOT auto-fallback on CLI rejection
        if self.log_file.exists():
            self.log_file.unlink()
        self.set_behavior({
            "sessions": live_sessions,
            "worktree_map": {"antigravity:t9-wt": "/tmp/wt9"},
            "sessions_reject_source_managed": True,
            "sessions_reject_source_rc": 2,
        })
        p_mgd_rej = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            ["--workspace", str(ws), "--card", "T9", "--source", "managed", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_mgd_rej.returncode, 1)
        d_mgd_rej = json.loads(p_mgd_rej.stdout)
        self.assertEqual(d_mgd_rej["source"], "managed")
        self.assertEqual(d_mgd_rej["errors"][0]["host_returncode"], 2)
        mgd_calls = [c["args"] for c in self.read_mock_calls() if "sessions" in c["args"]]
        self.assertEqual(len(mgd_calls), 1)
        self.assertIn("--source", mgd_calls[0])

        # 3. Concurrent delete-info speedup + 100% deterministic ordering parity with --workers 1
        staggered = {cand_keys[i]: 0.55 - i * 0.06 for i in range(6)}
        staggered["antigravity:t9-wt"] = 0.50
        self.set_behavior({
            "sessions": live_sessions,
            "worktree_map": {"antigravity:t9-wt": "/tmp/wt9"},
            "delete_info_delay_by_key": staggered,
        })
        t0_s = time.perf_counter()
        p_ser_t = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            ["--workspace", str(ws), "--card", "T9", "--workers", "1", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        dt_ser = time.perf_counter() - t0_s
        self.assertEqual(p_ser_t.returncode, 0)
        t0_c = time.perf_counter()
        p_conc = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            ["--workspace", str(ws), "--card", "T9", "--workers", "6", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        dt_conc = time.perf_counter() - t0_c
        self.assertEqual(p_conc.returncode, 0, msg=p_conc.stdout + p_conc.stderr)
        d_conc = json.loads(p_conc.stdout)
        self.assertLess(dt_conc, dt_ser * 0.75, msg=f"concurrent ({dt_conc:.2f}s) not meaningfully faster than serial ({dt_ser:.2f}s)")
        self.assertEqual(d_conc["candidates"], d_serial["candidates"])
        self.assertEqual(d_conc["protected"], d_serial["protected"])

        # 4. Read-only delete-info timeout retry (1x): verify exact per-key attempt counts (2, 2, 1 for non-124)
        marker_dir = self.behavior_file.parent / "_mock_di_once"
        if marker_dir.exists():
            shutil.rmtree(marker_dir)
        if self.log_file.exists():
            self.log_file.unlink()
        self.set_behavior({
            "sessions": [
                {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                {"sessionKey": cand_keys[1], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                {"sessionKey": cand_keys[2], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            ],
            "delete_info_timeout_once_keys": [cand_keys[0]],
            "delete_info_timeout_sleep_sec": 3.5,
            "delete_info_delay_by_key": {cand_keys[1]: 3.5},
            "delete_info_fail_keys": [cand_keys[2]],
        })
        p_retry = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T9",
                "--timeout", "2", "--list-timeout", "10", "--workers", "3",
                "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli),
            ],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_retry.returncode, 0, msg=p_retry.stdout + p_retry.stderr)
        d_retry = json.loads(p_retry.stdout)
        self.assertEqual([c["sessionKey"] for c in d_retry["candidates"]], [cand_keys[0]])
        prot_retry = {p["sessionKey"]: p for p in d_retry["protected"]}
        self.assertEqual(prot_retry[cand_keys[1]]["reason"], "delete_info_failed")
        self.assertIn("timeout after 2s", prot_retry[cand_keys[1]]["detail"])
        self.assertEqual(prot_retry[cand_keys[2]]["reason"], "delete_info_failed")
        di_counts: dict[str, int] = {}
        for c in self.read_mock_calls():
            if "delete-info" in c["args"] and "--session" in c["args"]:
                k = c["args"][c["args"].index("--session") + 1]
                di_counts[k] = di_counts.get(k, 0) + 1
        self.assertEqual(di_counts.get(cand_keys[0]), 2, msg=f"transient timeout must try exactly twice: {di_counts}")
        self.assertEqual(di_counts.get(cand_keys[1]), 2, msg=f"persistent timeout must try exactly twice: {di_counts}")
        self.assertEqual(di_counts.get(cand_keys[2]), 1, msg=f"non-124 failure must NOT retry: {di_counts}")

        # 5. Mutation (`session delete`) timeout MUST NOT auto-retry (strictly 1 call -> host_action_failed)
        if self.log_file.exists():
            self.log_file.unlink()
        self.set_behavior({
            "sessions": [
                {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            ],
            "delete_delay_by_key": {cand_keys[0]: 3.5},
        })
        p_del_to = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T9", "--apply",
                "--timeout", "2", "--list-timeout", "10",
                "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli),
            ],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_del_to.returncode, 1, msg=p_del_to.stdout + p_del_to.stderr)
        d_del_to = json.loads(p_del_to.stdout)
        self.assertFalse(d_del_to["ok"])
        self.assertEqual(d_del_to["executed"], [])
        self.assertEqual(d_del_to["errors"][0]["reason"], "host_action_failed")
        self.assertEqual(d_del_to["errors"][0]["returncode"], 124)
        del_calls = [c["args"] for c in self.read_mock_calls() if "delete" in c["args"] and "delete-info" not in c["args"]]
        self.assertEqual(len(del_calls), 1, msg=f"session delete must NOT auto-retry on timeout: {del_calls}")

        # 6. Pre-apply live re-verification defeats TOCTOU mutations during concurrent delete-info
        seq_file = self.behavior_file.parent / "_mock_sessions_seq.txt"
        if seq_file.exists():
            seq_file.unlink()
        if self.log_file.exists():
            self.log_file.unlink()
        self.set_behavior({
            "sessions_sequence": [
                [
                    {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                    {"sessionKey": cand_keys[1], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                ],
                [
                    {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "running", "spawnedFrom": "antigravity:coord-top"},
                    {"sessionKey": "antigravity:new-child-of-c0", "workdir": str(ws), "runState": "running", "spawnedFrom": cand_keys[0]},
                    {"sessionKey": cand_keys[1], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                ],
            ],
            "on_delete_info_mutate": {
                "trigger_key": cand_keys[1],
                "rewrite_card_path": str(card_t9),
                "rewrite_card_text": "# T9 提速测试\n\n## 进度回写\n\n- 状态：⏳执行中\n",
            },
        })
        p_race = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T9", "--apply", "--workers", "2",
                "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli),
            ],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        # Restore card_t9 immediately
        card_t9.write_text("# T9 提速测试\n\n## 进度回写\n\n- 状态：✅已收口\n", encoding="utf-8", newline="\n")
        self.assertEqual(p_race.returncode, 0, msg=p_race.stdout + p_race.stderr)
        d_race = json.loads(p_race.stdout)
        self.assertEqual(d_race["executed"], [], msg=f"TOCTOU stale candidates must NOT execute: {d_race}")
        self.assertEqual(d_race["candidates"], [])
        self.assertEqual(d_race["summary"]["scanned"], d_race["summary"]["candidates"] + d_race["summary"]["protected"])
        race_del_calls = [c["args"] for c in self.read_mock_calls() if "delete" in c["args"] and "delete-info" not in c["args"]]
        self.assertEqual(race_del_calls, [])

        # 7. Error envelopes, duplicate JSON keys, non-bool delete-info ok/success, cross-action false receipt, NUL paths, raw ordering
        for raw_out, label in (
            ('{"ok":false,"error":"partial","sessions":[{"sessionKey":"antigravity:t9-c0","workdir":"' + str(ws).replace("\\", "\\\\") + '","runState":"completed","spawnedFrom":"antigravity:coord-top"}]}', "list_ok_false"),
            ('[{"sessionKey":"antigravity:t9-c0","workdir":"' + str(ws).replace("\\", "\\\\") + '","runState":"running","runState":"completed","spawnedFrom":"antigravity:coord-top"}]', "dup_json_key"),
        ):
            self.set_behavior({"sessions_raw_stdout": raw_out, "sessions_raw_rc": 0})
            p_env = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T9", "--apply", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_env.returncode, 1, msg=f"{label} must fail-closed: {p_env.stdout}")
            self.assertFalse(json.loads(p_env.stdout)["ok"])

        # delete-info non-bool ok=0 / success=false -> protected; delete receipt ok=true,archived=false -> host_action_failed
        self.set_behavior({
            "sessions": [
                {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                {"sessionKey": cand_keys[1], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                {"sessionKey": cand_keys[2], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            ],
            "delete_info_by_key": {
                cand_keys[0]: {"rc": 0, "json": {"ok": 0, "worktreePath": None}},
                cand_keys[1]: {"rc": 0, "json": {"success": False, "worktreePath": None}},
            },
            "delete_by_key": {
                cand_keys[2]: {"rc": 0, "json": {"ok": True, "archived": False}},
            },
        })
        p_rec = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            ["--workspace", str(ws), "--card", "T9", "--apply", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_rec.returncode, 1)
        d_rec = json.loads(p_rec.stdout)
        rec_prot = {p["sessionKey"]: p["reason"] for p in d_rec["protected"]}
        self.assertEqual(rec_prot[cand_keys[0]], "delete_info_failed")
        self.assertEqual(rec_prot[cand_keys[1]], "delete_info_failed")
        self.assertEqual(d_rec["executed"], [])
        self.assertEqual(d_rec["errors"][0]["reason"], "host_action_failed")

        # Raw ordering preservation across normal + malformed + duplicate + NUL workdir entries
        self.set_behavior({
            "sessions": [
                {"sessionKey": "antigravity:coord-top", "workdir": str(ws), "runState": "running"},
                "not-a-dict",
                {"sessionKey": "dup-k", "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                {"workdir": str(ws), "runState": "completed"},
                {"sessionKey": "dup-k", "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                {"sessionKey": "nul-wd", "workdir": str(ws) + "\x00bad", "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
            ],
        })
        p_ord = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            ["--workspace", str(ws), "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_ord.returncode, 0, msg=p_ord.stdout + p_ord.stderr)
        d_ord = json.loads(p_ord.stdout)
        self.assertEqual(
            [p["sessionKey"] for p in d_ord["protected"]],
            ["antigravity:coord-top", None, "dup-k", None, "dup-k", "nul-wd"],
        )
        self.assertEqual(d_ord["protected"][-1]["reason"], "malformed_session_entry")

        # NUL path in ledger -> structured ledger_corrupted (0 host calls, no ValueError crash)
        nul_state = self.tmp / "nul_ledger_state"
        nul_state.mkdir(parents=True, exist_ok=True)
        (nul_state / "executor-dispatcher-state.json").write_text(
            json.dumps({"records": {"fp1": {"card_id": "T9", "workspace": str(ws) + "\x00x", "status": "success", "sessionKey": "k1"}}}),
            encoding="utf-8",
        )
        p_nul_led = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            ["--workspace", str(ws), "--state-dir", str(nul_state), "--mirasim-bin", str(self.mock_cli)],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_nul_led.returncode, 1)
        d_nul_led = json.loads(p_nul_led.stdout)
        self.assertFalse(d_nul_led["ok"])
        self.assertEqual(d_nul_led["errors"][0]["reason"], "ledger_corrupted")

        # 8. ThreadPoolExecutor dispatch failure -> structured audit JSON (ok=False, unfinished protected)
        spec = importlib.util.spec_from_file_location("ms_pool_mod", str(MANAGE_SESSIONS_SCRIPT))
        assert spec and spec.loader
        ms_mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = ms_mod
        try:
            spec.loader.exec_module(ms_mod)
            self.set_behavior({
                "sessions": [
                    {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                    {"sessionKey": cand_keys[1], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                ],
            })
            import io
            from contextlib import redirect_stdout

            buf = io.StringIO()
            with mock.patch.object(ms_mod.concurrent.futures, "ThreadPoolExecutor", side_effect=RuntimeError("can't start new thread")):
                with mock.patch.dict(
                    os.environ,
                    {"MOCK_BEHAVIOR_FILE": str(self.behavior_file), "MOCK_LOG_FILE": str(self.log_file)},
                    clear=False,
                ):
                    os.environ.pop("MIRASIM_SESSION_KEY", None)
                    os.environ.pop("MIRASIM_CURRENT_SESSION", None)
                    with redirect_stdout(buf):
                        rc_pool = ms_mod.main([
                            "--workspace", str(ws), "--card", "T9", "--workers", "2",
                            "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli),
                        ])
            self.assertEqual(rc_pool, 1, msg=buf.getvalue())
            d_pool = json.loads(buf.getvalue())
            self.assertFalse(d_pool["ok"], msg=buf.getvalue())
            self.assertEqual(d_pool["candidates"], [], msg=buf.getvalue())
            self.assertEqual(d_pool["errors"][0].get("reason"), "delete_info_pool_failed", msg=buf.getvalue())
            self.assertEqual({p["sessionKey"]: p["reason"] for p in d_pool["protected"]}, {
                cand_keys[0]: "delete_info_failed",
                cand_keys[1]: "delete_info_failed",
            })

            # 9. Windows `.cmd` & early-exit launcher timeout MUST kill descendants within budget via Job Object
            if os.name == "nt":
                marker = self.tmp / "win_cmd_leak_marker.txt"
                child_py = self.tmp / "slow_child.py"
                child_py.write_text(
                    "import pathlib, time\ntime.sleep(2.6)\n"
                    f"pathlib.Path({str(marker)!r}).write_text('LEAKED', encoding='utf-8')\n",
                    encoding="utf-8",
                )
                wrap_cmd = self.tmp / "slow_wrapper.cmd"
                wrap_cmd.write_text(
                    f'@echo off\r\n"{sys.executable}" -B "{child_py}"\r\n',
                    encoding="utf-8",
                )
                t_w0 = time.perf_counter()
                w_rc, w_parsed, _, w_err = ms_mod.run_mirasim_json([str(wrap_cmd)], 4970, ["sessions"], timeout_sec=1)
                dt_w = time.perf_counter() - t_w0
                self.assertEqual(w_rc, 124)
                self.assertIsNone(w_parsed)
                self.assertIn("timeout after 1s", w_err)
                self.assertLess(dt_w, 1.8, msg=f"Windows .cmd timeout leaked past budget: {dt_w:.2f}s")

                # Early-exit launcher leaving descendant holding stdout pipe
                marker2 = self.tmp / "win_early_exit_leak.txt"
                child2_py = self.tmp / "slow_child2.py"
                child2_py.write_text(
                    "import pathlib, time\ntime.sleep(2.6)\n"
                    f"pathlib.Path({str(marker2)!r}).write_text('LEAKED2', encoding='utf-8')\n",
                    encoding="utf-8",
                )
                launcher_py = self.tmp / "early_launcher.py"
                launcher_py.write_text(
                    f"import subprocess, sys\nsubprocess.Popen([sys.executable, '-B', {str(child2_py)!r}])\n",
                    encoding="utf-8",
                )
                t_w1 = time.perf_counter()
                w2_rc, w2_parsed, _, w2_err = ms_mod.run_mirasim_json(
                    [sys.executable, "-B", str(launcher_py)], 4970, ["sessions"], timeout_sec=1
                )
                dt_w2 = time.perf_counter() - t_w1
                self.assertEqual(w2_rc, 124)
                self.assertIsNone(w2_parsed)
                self.assertIn("timeout after 1s", w2_err)
                self.assertLess(dt_w2, 1.8, msg=f"Early-exit launcher timeout leaked past budget: {dt_w2:.2f}s")
                time.sleep(2.2)
                self.assertFalse(marker.exists(), msg="Descendant of .cmd survived timeout and wrote marker!")
                self.assertFalse(marker2.exists(), msg="Descendant of early-exit launcher survived timeout!")

            # 10. Strict control-char/JSON/receipt/TOCTOU regressions: C1 control char (U+0085), NaN JSON rejection, explicit source_mismatch,
            #     wrong-key deleted/archived string receipt, mid-batch TOCTOU & worktree re-verify, worker exception errors[]
            self.set_behavior({
                "sessions": [
                    {"sessionKey": "P\u0085Q", "workdir": str(ws), "runState": "completed", "clientRef": "cref-opt-key", "spawnedFrom": "antigravity:coord-top"},
                    {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "source": "native", "spawnedFrom": "antigravity:coord-top"},
                ],
            })
            p_r2a = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T9", "--source", "managed", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_r2a.returncode, 0, msg=p_r2a.stdout + p_r2a.stderr)
            d_r2a = json.loads(p_r2a.stdout)
            self.assertEqual(d_r2a["candidates"], [])
            # Note: mock filters source=='native' under --source managed; inject raw stdout to simulate host ignoring --source
            self.set_behavior({
                "sessions_raw_stdout": json.dumps([
                    {"sessionKey": "P\u0085Q", "workdir": str(ws), "runState": "completed", "clientRef": "cref-opt-key", "spawnedFrom": "antigravity:coord-top"},
                    {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "source": "native", "spawnedFrom": "antigravity:coord-top"},
                ]),
                "sessions_raw_rc": 0,
            })
            p_r2b = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T9", "--source", "managed", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_r2b.returncode, 0, msg=p_r2b.stdout + p_r2b.stderr)
            d_r2b = json.loads(p_r2b.stdout)
            r2b_prot = {p["sessionKey"]: p["reason"] for p in d_r2b["protected"]}
            self.assertEqual(r2b_prot["P\u0085Q"], "malformed_session_entry")
            self.assertEqual(r2b_prot[cand_keys[0]], "source_mismatch")

            # Non-finite NaN JSON rejected fail-closed (strict RFC 8259)
            self.set_behavior({
                "sessions_raw_stdout": '[{"sessionKey":"antigravity:t9-c0","workdir":"' + str(ws).replace("\\", "\\\\") + '","runState":NaN,"spawnedFrom":"antigravity:coord-top"}]',
                "sessions_raw_rc": 0,
            })
            p_nan = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T9", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_nan.returncode, 1)
            self.assertFalse(json.loads(p_nan.stdout)["ok"])

            # Action receipt with wrong deleted/archived string key -> host_action_unconfirmed
            self.set_behavior({
                "sessions": [{"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"}],
                "delete_by_key": {cand_keys[0]: {"rc": 0, "json": {"ok": True, "deleted": cand_keys[1]}}},
            })
            p_wkey = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T9", "--apply", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_wkey.returncode, 1)
            d_wkey = json.loads(p_wkey.stdout)
            self.assertEqual(d_wkey["executed"], [])
            self.assertEqual(d_wkey["errors"][0]["reason"], "host_action_unconfirmed")

            # Mid-batch TOCTOU: deleting c0 reopens T9 card -> c1 MUST be blocked by per-item re-verify!
            if self.log_file.exists():
                self.log_file.unlink()
            dyn_wt = self.behavior_file.parent / "_mock_dynamic_wt.json"
            if dyn_wt.exists():
                dyn_wt.unlink()
            self.set_behavior({
                "sessions": [
                    {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                    {"sessionKey": cand_keys[1], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                ],
                "on_delete_mutate": {
                    "trigger_key": cand_keys[0],
                    "rewrite_card_path": str(card_t9),
                    "rewrite_card_text": "# T9 提速测试\n\n## 进度回写\n\n- 状态：⏳执行中\n",
                },
            })
            p_mid = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T9", "--apply", "--workers", "2", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            card_t9.write_text("# T9 提速测试\n\n## 进度回写\n\n- 状态：✅已收口\n", encoding="utf-8", newline="\n")
            self.assertEqual(p_mid.returncode, 0, msg=p_mid.stdout + p_mid.stderr)
            d_mid = json.loads(p_mid.stdout)
            self.assertEqual([e["sessionKey"] for e in d_mid["executed"]], [cand_keys[0]])
            self.assertEqual({p["sessionKey"]: p["reason"] for p in d_mid["protected"]}.get(cand_keys[1]), "open_card_active_session")

            # Newly attached worktree during concurrent probe window -> blocked by per-item fresh delete-info!
            if dyn_wt.exists():
                dyn_wt.unlink()
            self.set_behavior({
                "sessions": [
                    {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                    {"sessionKey": cand_keys[1], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                ],
                "on_delete_info_mutate": {
                    "trigger_key": cand_keys[1],
                    "attach_worktree_key": cand_keys[0],
                    "attach_worktree_path": "/tmp/newly-attached-wt",
                },
            })
            p_wt_race = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T9", "--apply", "--workers", "1", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            if dyn_wt.exists():
                dyn_wt.unlink()
            self.assertEqual(p_wt_race.returncode, 0, msg=p_wt_race.stdout + p_wt_race.stderr)
            d_wt_race = json.loads(p_wt_race.stdout)
            self.assertEqual([e["sessionKey"] for e in d_wt_race["executed"]], [cand_keys[1]])
            self.assertEqual({p["sessionKey"]: p["reason"] for p in d_wt_race["protected"]}.get(cand_keys[0]), "has_worktree")

            # Internal worker exception (both initial AND final probe) MUST emit errors[] & rc=1 without dropping prior executed
            buf_w = io.StringIO()
            with mock.patch.object(ms_mod, "_probe_delete_info", side_effect=RuntimeError("boom-worker")):
                with mock.patch.dict(
                    os.environ,
                    {"MOCK_BEHAVIOR_FILE": str(self.behavior_file), "MOCK_LOG_FILE": str(self.log_file)},
                    clear=False,
                ):
                    os.environ.pop("MIRASIM_SESSION_KEY", None)
                    os.environ.pop("MIRASIM_CURRENT_SESSION", None)
                    with redirect_stdout(buf_w):
                        rc_wex = ms_mod.main([
                            "--workspace", str(ws), "--card", "T9", "--workers", "2",
                            "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli),
                        ])
            self.assertEqual(rc_wex, 1, msg=buf_w.getvalue())
            d_wex = json.loads(buf_w.getvalue())
            self.assertFalse(d_wex["ok"])
            self.assertEqual(d_wex["errors"][0]["reason"], "delete_info_worker_exception")

            # 11. Null/overflow/receipt/drift regressions: explicit source=null, 1e999 float overflow, non-string/null action receipt field,
            #     final delete-info exception preserving prior executed, and ledger status drift (success -> voided)
            self.set_behavior({
                "sessions_raw_stdout": json.dumps([
                    {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "source": None, "spawnedFrom": "antigravity:coord-top"},
                ]),
                "sessions_raw_rc": 0,
            })
            p_nullsrc = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T9", "--source", "managed", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_nullsrc.returncode, 0, msg=p_nullsrc.stdout + p_nullsrc.stderr)
            self.assertEqual({p["sessionKey"]: p["reason"] for p in json.loads(p_nullsrc.stdout)["protected"]}.get(cand_keys[0]), "source_mismatch")

            # 1e999 float overflow rejected fail-closed at parse time (never breaks json.dumps allow_nan=False)
            self.set_behavior({
                "sessions_raw_stdout": '[{"sessionKey":"antigravity:t9-c0","workdir":"' + str(ws).replace("\\", "\\\\") + '","runState":1e999,"spawnedFrom":"antigravity:coord-top"}]',
                "sessions_raw_rc": 0,
            })
            p_ovf = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T9", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_ovf.returncode, 1)
            self.assertFalse(json.loads(p_ovf.stdout)["ok"])

            # Non-string / null action field in receipt (`deleted`: null/0/1/{}/[]) -> host_action_unconfirmed
            for bad_act_val in (None, 0, 1, {}, []):
                self.set_behavior({
                    "sessions": [{"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"}],
                    "delete_by_key": {cand_keys[0]: {"rc": 0, "json": {"ok": True, "deleted": bad_act_val}}},
                })
                p_badv = self.run_script(
                    MANAGE_SESSIONS_SCRIPT,
                    ["--workspace", str(ws), "--card", "T9", "--apply", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                    clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
                )
                self.assertEqual(p_badv.returncode, 1, msg=f"bad_act_val={bad_act_val!r}: {p_badv.stdout}")
                d_badv = json.loads(p_badv.stdout)
                self.assertEqual(d_badv["executed"], [])
                self.assertEqual(d_badv["errors"][0]["reason"], "host_action_unconfirmed")

            # Final delete-info exception on candidate B preserves candidate A's executed[] + emits full audit JSON (rc=1)
            self.set_behavior({
                "sessions": [
                    {"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                    {"sessionKey": cand_keys[1], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"},
                ],
            })
            real_probe = ms_mod._probe_delete_info
            call_counts: dict[str, int] = {}

            def _flaky_final_probe(mcmd, port, skey, *, timeout_sec, max_timeout_retries=1):
                call_counts[skey] = call_counts.get(skey, 0) + 1
                if skey == cand_keys[1] and call_counts[skey] >= 2:
                    raise RuntimeError("late-final-probe-boom")
                return real_probe(mcmd, port, skey, timeout_sec=timeout_sec, max_timeout_retries=max_timeout_retries)

            buf_late = io.StringIO()
            with mock.patch.object(ms_mod, "_probe_delete_info", side_effect=_flaky_final_probe):
                with mock.patch.dict(
                    os.environ,
                    {"MOCK_BEHAVIOR_FILE": str(self.behavior_file), "MOCK_LOG_FILE": str(self.log_file)},
                    clear=False,
                ):
                    os.environ.pop("MIRASIM_SESSION_KEY", None)
                    os.environ.pop("MIRASIM_CURRENT_SESSION", None)
                    with redirect_stdout(buf_late):
                        rc_late = ms_mod.main([
                            "--workspace", str(ws), "--card", "T9", "--apply", "--workers", "1",
                            "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli),
                        ])
            self.assertEqual(rc_late, 1, msg=buf_late.getvalue())
            d_late = json.loads(buf_late.getvalue())
            self.assertFalse(d_late["ok"])
            self.assertEqual([e["sessionKey"] for e in d_late["executed"]], [cand_keys[0]])
            self.assertEqual({p["sessionKey"]: p["reason"] for p in d_late["protected"]}.get(cand_keys[1]), "delete_info_failed")
            self.assertEqual(d_late["errors"][0]["reason"], "delete_info_worker_exception")

            # Ledger status drift (success -> voided) during probe window -> stale_snapshot_changed (0 mutation)
            drift_state = self.tmp / "drift_ledger_state"
            drift_state.mkdir(parents=True, exist_ok=True)
            drift_led = drift_state / "executor-dispatcher-state.json"
            drift_led.write_text(
                json.dumps({"records": {"fp-d0": {"card_id": "T9", "workspace": str(ws), "status": "success", "session_key": cand_keys[0]}}}),
                encoding="utf-8",
            )
            self.set_behavior({
                "sessions": [{"sessionKey": cand_keys[0], "workdir": str(ws), "runState": "completed", "spawnedFrom": "antigravity:coord-top"}],
                "on_delete_info_mutate": {
                    "trigger_key": cand_keys[0],
                    "rewrite_ledger_path": str(drift_led),
                    "rewrite_ledger_text": json.dumps({"records": {"fp-d0": {"card_id": "T9", "workspace": str(ws), "status": "voided", "session_key": cand_keys[0]}}}),
                },
            })
            p_drift = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T9", "--apply", "--state-dir", str(drift_state), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_drift.returncode, 0, msg=p_drift.stdout + p_drift.stderr)
            d_drift = json.loads(p_drift.stdout)
            self.assertEqual(d_drift["executed"], [])
            self.assertEqual({p["sessionKey"]: p["reason"] for p in d_drift["protected"]}.get(cand_keys[0]), "stale_snapshot_changed")
        finally:
            sys.modules.pop(spec.name, None)


class TestT9ResilienceAndCompat(MirasimToolsTestBase):
    """T9 real-world defect fixes: manage_sessions done/string-receipt, prefix reviewer rows, and void/fail recovery."""

    def test_t9_manage_sessions_done_phase_and_string_receipt(self) -> None:
        ws = self.tmp / "t9_ms_ws"
        cards_dir = ws / "文档" / "任务卡"
        cards_dir.mkdir(parents=True, exist_ok=True)
        (cards_dir / "T8_护眼调研.md").write_text(
            "# T8 护眼调研\n\n## 进度回写\n\n- 状态：✅已收口\n- 执行方：家族【Google】\n",
            encoding="utf-8",
            newline="\n",
        )
        skeys = [
            "codex:t8-done-completed",
            "codex:t8-done-no-runstate",
            "codex:t8-done-running-runstate",
            "codex:t8-done-running-flag",
            "codex:t8-done-unsettled",
        ]
        state_dir = self.tmp / "t9_ms_state"
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "executor-dispatcher-state.json").write_text(
            json.dumps({
                "records": {
                    f"fp-{i}": {"card_id": "T8", "workspace": str(ws), "status": "success", "session_key": sk}
                    for i, sk in enumerate(skeys)
                }
            }),
            encoding="utf-8",
        )

        # 1. phase="done" terminal eligibility & fail-closed guards
        self.set_behavior({
            "sessions": [
                {"sessionKey": "antigravity:coord-top", "workdir": str(ws), "runState": "running"},
                {"sessionKey": "codex:t8-done-completed", "workdir": str(ws), "phase": "done", "runState": "completed", "running": False, "settled": True, "spawnedFrom": "antigravity:coord-top"},
                {"sessionKey": "codex:t8-done-no-runstate", "workdir": str(ws), "phase": "done", "spawnedFrom": "antigravity:coord-top"},
                {"sessionKey": "codex:t8-done-running-runstate", "workdir": str(ws), "phase": "done", "runState": "running", "spawnedFrom": "antigravity:coord-top"},
                {"sessionKey": "codex:t8-done-running-flag", "workdir": str(ws), "phase": "done", "runState": "completed", "running": True, "spawnedFrom": "antigravity:coord-top"},
                {"sessionKey": "codex:t8-done-unsettled", "workdir": str(ws), "phase": "done", "runState": "completed", "settled": False, "spawnedFrom": "antigravity:coord-top"},
            ],
        })
        p_dry = self.run_script(
            MANAGE_SESSIONS_SCRIPT,
            ["--workspace", str(ws), "--card", "T8", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
            clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
        )
        self.assertEqual(p_dry.returncode, 0, msg=p_dry.stdout + p_dry.stderr)
        d_dry = json.loads(p_dry.stdout)
        self.assertEqual(
            {c["sessionKey"] for c in d_dry["candidates"]},
            {"codex:t8-done-completed", "codex:t8-done-no-runstate"},
            msg=d_dry,
        )
        prot = {p["sessionKey"]: p["reason"] for p in d_dry["protected"]}
        self.assertEqual(prot.get("codex:t8-done-running-runstate"), "active_run_state")
        self.assertEqual(prot.get("codex:t8-done-running-flag"), "active_session")
        self.assertEqual(prot.get("codex:t8-done-unsettled"), "unsettled_session")

        # 2. --apply exact string receipt {"deleted": "<skey>"} (delete) and {"archived": "<skey>"} (archive)
        target_key = "codex:t8-done-completed"
        for action, field, by_key in (
            ("delete", "deleted", "delete_by_key"),
            ("archive", "archived", "archive_by_key"),
        ):
            self.set_behavior({
                "sessions": [{"sessionKey": target_key, "workdir": str(ws), "phase": "done", "runState": "completed", "spawnedFrom": "antigravity:coord-top"}],
                by_key: {target_key: {"rc": 0, "json": {field: target_key}}},
            })
            p_ok = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T8", "--action", action, "--apply", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_ok.returncode, 0, msg=f"{action} exact string receipt failed: {p_ok.stdout}\n{p_ok.stderr}")
            d_ok = json.loads(p_ok.stdout)
            self.assertTrue(d_ok["ok"])
            self.assertEqual([e["sessionKey"] for e in d_ok["executed"]], [target_key])
            self.assertEqual(d_ok["errors"], [])

        # 3. Negative string/invalid/contradictory receipts stay strictly fail-closed
        bad_cases = [
            ("delete", "delete_by_key", {"deleted": ""}, "host_action_unconfirmed"),
            ("delete", "delete_by_key", {"deleted": False}, "host_action_failed"),
            ("delete", "delete_by_key", {"deleted": "codex:wrong-key"}, "host_action_unconfirmed"),
            ("delete", "delete_by_key", {"deleted": 123}, "host_action_unconfirmed"),
            ("delete", "delete_by_key", {"archived": target_key}, "host_action_unconfirmed"),
            ("delete", "delete_by_key", {"deleted": target_key, "archived": "wrong"}, "host_action_unconfirmed"),
            ("delete", "delete_by_key", {"ok": True, "archived": "wrong"}, "host_action_unconfirmed"),
            ("delete", "delete_by_key", {"deleted": target_key, "archived": target_key}, "host_action_unconfirmed"),
            ("delete", "delete_by_key", {"ok": True, "archived": True}, "host_action_unconfirmed"),
            ("delete", "delete_by_key", {"ok": True, "archived": None}, "host_action_unconfirmed"),
            ("delete", "delete_by_key", {"ok": True, "archived": False}, "host_action_failed"),
            ("delete", "delete_by_key", {"deleted": target_key, "sessionKey": "codex:wrong-key"}, "host_action_unconfirmed"),
            ("delete", "delete_by_key", {"deleted": target_key, "ok": False}, "host_action_failed"),
            ("archive", "archive_by_key", {"archived": ""}, "host_action_unconfirmed"),
            ("archive", "archive_by_key", {"archived": False}, "host_action_failed"),
            ("archive", "archive_by_key", {"archived": "codex:wrong-key"}, "host_action_unconfirmed"),
            ("archive", "archive_by_key", {"deleted": target_key}, "host_action_unconfirmed"),
            ("archive", "archive_by_key", {"archived": target_key, "deleted": "wrong"}, "host_action_unconfirmed"),
            ("archive", "archive_by_key", {"ok": True, "deleted": "wrong"}, "host_action_unconfirmed"),
            ("archive", "archive_by_key", {"archived": target_key, "deleted": target_key}, "host_action_unconfirmed"),
            ("archive", "archive_by_key", {"ok": True, "deleted": True}, "host_action_unconfirmed"),
            ("archive", "archive_by_key", {"ok": True, "deleted": False}, "host_action_failed"),
        ]
        for action, by_key, receipt, expected_reason in bad_cases:
            self.set_behavior({
                "sessions": [{"sessionKey": target_key, "workdir": str(ws), "phase": "done", "runState": "completed", "spawnedFrom": "antigravity:coord-top"}],
                by_key: {target_key: {"rc": 0, "json": receipt}},
            })
            p_bad = self.run_script(
                MANAGE_SESSIONS_SCRIPT,
                ["--workspace", str(ws), "--card", "T8", "--action", action, "--apply", "--state-dir", str(state_dir), "--mirasim-bin", str(self.mock_cli)],
                clear_env=("MIRASIM_SESSION_KEY", "MIRASIM_CURRENT_SESSION"),
            )
            self.assertEqual(p_bad.returncode, 1, msg=f"{action} {receipt!r} must fail: {p_bad.stdout}")
            d_bad = json.loads(p_bad.stdout)
            self.assertEqual(d_bad["executed"], [])
            self.assertEqual(d_bad["errors"][0]["reason"], expected_reason, msg=f"{action} {receipt!r}: {d_bad}")

    def test_t9_trigger_review_prefix_reviewer_rows(self) -> None:
        card_text = textwrap.dedent(
            """\
            # T9 前缀复核行解析
            > 依赖：无
            > 产物类型：分析建模　复核要求：跨家族　成品给谁看：内部
            > 指定复核助手：CodeReviewer

            ## 进度回写
            - 状态：🟡待复核
            - 执行方：工具【Antigravity】/ 模型【Gemini 4 Neon】/ 家族【Google】/ 开工【2026-12-31】/ 交回【2026-12-31】
            - 一审复核方：工具【CLI】/ 模型【GLM-5.3】/ 家族【GLM】
            - 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】
            - 终审复核方：工具【CLI】/ 模型【MiniMax-M4】/ 家族【MiniMax】
            - R2 复核方：工具【CLI】/ 模型【DeepSeek-V4】/ 家族【DeepSeek】
            - r3-复核方：工具【CLI】/ 模型【Claude】/ 家族【Anthropic】
            跨家族复核方：工具【CLI】/ 模型【Qwen】/ 家族【Alibaba】
            - 复核方（后缀兼容）：工具【CLI】/ 模型【Kimi】/ 家族【Moonshot】
            - 复核报告：文档/T9_独立复核_Google.md
            - 指定复核助手：@Google
            - 复核要求：跨家族（Google）
            - 外部复核方：工具【CLI】/ 模型【Gemini】/ 家族【Google】
            <!-- - 初审复核方：工具【CLI】/ 模型【Gemini】/ 家族【Google】 -->
            ```markdown
            - 三审复核方：工具【CLI】/ 模型【Gemini】/ 家族【Google】
            ```

            ## 节外内容
            - 二审复核方：工具【CLI】/ 模型【Gemini】/ 家族【Google】

            ## 📋 独立复核方提示词
            ```text
            请冷读复核 T9。
            ```
            """
        )
        ws = self.make_workspace(card_id="T9", card_text=card_text)
        p_dry = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T9",
                "--mode", "mcp-lock", "--dry-run",
                "--config", str(self.config_path),
            ],
        )
        self.assertEqual(p_dry.returncode, 0, msg=p_dry.stdout + p_dry.stderr)
        out = json.loads(p_dry.stdout)
        rows = out["existing_reviewer_rows"]
        labels = [r["label"] for r in rows]
        self.assertEqual(
            labels,
            ["一审复核方", "二审复核方", "终审复核方", "R2 复核方", "r3-复核方", "跨家族复核方", "复核方（后缀兼容）"],
            msg=rows,
        )
        all_fams = {f for r in rows for f in r["families"]}
        self.assertEqual(all_fams, {"GLM", "OpenAI", "MiniMax", "DeepSeek", "Anthropic", "Alibaba", "Moonshot"})
        self.assertNotIn("Google", all_fams)

    def test_t9_trigger_review_void_fail_suggested_recovery(self) -> None:
        ws = self.make_workspace(card_id="T91")
        state_path = self.tmp / "t9_recovery_state.json"
        lock_dir = self.tmp / "t9_recovery_locks"

        # Config with GLM having 2 fallbacks + cross-family Codex alternative
        cfg_multi = self.tmp / "cfg_multi.json"
        cfg_multi.write_text(
            json.dumps({
                "version": 2,
                "default_port": 4970,
                "default_room": "general",
                "code_order": ["glm", "codex"],
                "prose_order": ["glm", "codex"],
                "assistants": {
                    "glm": {
                        "name": "@GLM",
                        "family": "GLM",
                        "source": "tkhb-primary",
                        "prompt_fallback": {"agent": "codex", "model": "glm-5.3", "source": "tkhb-primary"},
                        "fallbacks": [
                            {"source": "zhipu-direct", "agent": "codex", "model": "glm-5.3"},
                            {"source": "backup-2", "agent": "codex", "model": "glm-5.3"},
                        ],
                    },
                    "codex": {
                        "name": "@codex",
                        "family": "OpenAI",
                        "source": "openai-native",
                        "prompt_fallback": {"agent": "codex", "model": "gpt-6", "source": "openai-native"},
                        "fallbacks": [],
                    },
                },
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # 1. Lock primary (mcp-lock) -> --fail -> returns 2 suggestions: fallback[0] (zhipu-direct) + --next-reviewer
        p_lock = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T91", "--reviewer", "glm",
                "--mode", "mcp-lock", "--config", str(cfg_multi),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_lock.returncode, 0, msg=p_lock.stdout + p_lock.stderr)
        fp1 = json.loads(p_lock.stdout)["fp"]

        p_fail = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--fail", "--fp", fp1, "--error", "HTTP 429 rate limit",
                "--config", str(cfg_multi),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_fail.returncode, 0, msg=p_fail.stdout + p_fail.stderr)
        d_fail = json.loads(p_fail.stdout)
        for req_k in ("ok", "action", "fp", "error", "failed_at", "lock_removed", "suggested_recovery"):
            self.assertIn(req_k, d_fail)
        self.assertEqual(d_fail["action"], "MARKED_FAILURE")
        sugs1 = d_fail["suggested_recovery"]
        self.assertEqual(len(sugs1), 2, msg=sugs1)
        self.assertIn("--fallback-source zhipu-direct", sugs1[0])
        self.assertIn("--mode mcp-lock", sugs1[0])
        self.assertIn("--card T91", sugs1[0])
        self.assertIn("--next-reviewer", sugs1[1])
        self.assertNotIn(sys.executable, sugs1[0])
        self.assertNotIn(str(TRIGGER_SCRIPT), sugs1[0])

        # 2. Lock fallback[0] (zhipu-direct) -> --void -> advances to fallback[1] (backup-2) + --next-reviewer
        p_lock2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T91", "--reviewer", "glm",
                "--fallback-source", "zhipu-direct",
                "--mode", "mcp-lock", "--config", str(cfg_multi),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_lock2.returncode, 0, msg=p_lock2.stdout + p_lock2.stderr)
        fp2 = json.loads(p_lock2.stdout)["fp"]

        p_void = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--void", fp2, "--reason", "zhipu-direct 429",
                "--config", str(cfg_multi),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_void.returncode, 0, msg=p_void.stdout + p_void.stderr)
        d_void = json.loads(p_void.stdout)
        for req_k in ("ok", "action", "fp", "void_reason", "lock_removed", "removed_locks", "suggested_recovery"):
            self.assertIn(req_k, d_void)
        self.assertEqual(d_void["action"], "VOIDED")
        sugs2 = d_void["suggested_recovery"]
        self.assertEqual(len(sugs2), 2, msg=sugs2)
        self.assertIn("--fallback-source backup-2", sugs2[0])
        self.assertIn("--next-reviewer", sugs2[1])

        # Idempotent second --void (ALREADY_VOIDED) also keeps suggested_recovery
        p_void_dup = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--void", fp2, "--reason", "dup",
                "--config", str(cfg_multi),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_void_dup.returncode, 0, msg=p_void_dup.stdout + p_void_dup.stderr)
        d_vdup = json.loads(p_void_dup.stdout)
        self.assertEqual(d_vdup["action"], "ALREADY_VOIDED")
        self.assertEqual(d_vdup["suggested_recovery"], sugs2)

        # 3. Exhausted fallbacks (backup-2) -> only --next-reviewer (1 suggestion); missing config -> []
        p_lock3 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T91", "--reviewer", "glm",
                "--fallback-source", "backup-2",
                "--mode", "mcp-lock", "--config", str(cfg_multi),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_lock3.returncode, 0, msg=p_lock3.stdout + p_lock3.stderr)
        fp3 = json.loads(p_lock3.stdout)["fp"]
        p_void3 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--void", fp3, "--reason", "all glm fallbacks exhausted",
                "--config", str(cfg_multi),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_void3.returncode, 0, msg=p_void3.stdout + p_void3.stderr)
        sugs3 = json.loads(p_void3.stdout)["suggested_recovery"]
        self.assertEqual(len(sugs3), 1, msg=sugs3)
        self.assertIn("--next-reviewer", sugs3[0])

        # Missing config never breaks --void and returns suggested_recovery == []
        p_lock4 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T91", "--reviewer", "codex",
                "--mode", "mcp-lock", "--config", str(cfg_multi),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_lock4.returncode, 0, msg=p_lock4.stdout + p_lock4.stderr)
        fp4 = json.loads(p_lock4.stdout)["fp"]
        p_fail_nocfg = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--fail", "--fp", fp4, "--error", "timeout",
                "--config", str(self.tmp / "nonexistent_cfg.json"),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_fail_nocfg.returncode, 0, msg=p_fail_nocfg.stdout + p_fail_nocfg.stderr)
        self.assertEqual(json.loads(p_fail_nocfg.stdout)["suggested_recovery"], [])

        # 4. Single-reviewer config with no fallbacks & no cross-family alt -> suggested_recovery == []
        cfg_single = self.tmp / "cfg_single.json"
        cfg_single.write_text(
            json.dumps({
                "version": 2,
                "code_order": ["glm", "google_exec"],
                "prose_order": ["glm", "google_exec"],
                "assistants": {
                    "glm": {
                        "name": "@GLM",
                        "family": "GLM",
                        "prompt_fallback": {"agent": "codex", "model": "glm-5.3"},
                        "fallbacks": [],
                    },
                    "google_exec": {
                        "name": "@Gem",
                        "family": "Google",
                        "prompt_fallback": {"agent": "antigravity", "model": "gemini-4-neon"},
                        "fallbacks": [],
                    },
                },
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        p_lock5 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T91", "--reviewer", "glm",
                "--mode", "mcp-lock", "--config", str(cfg_single),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_lock5.returncode, 0, msg=p_lock5.stdout + p_lock5.stderr)
        fp5 = json.loads(p_lock5.stdout)["fp"]
        p_void5 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--void", fp5, "--reason", "no alt reviewer",
                "--config", str(cfg_single),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_void5.returncode, 0, msg=p_void5.stdout + p_void5.stderr)
        self.assertEqual(json.loads(p_void5.stdout)["suggested_recovery"], [])

        # 5. Mode A (chat) record with fallbacks promotes --fallback-source mode to prompt (avoids CHAT_MODE_UNSUPPORTED)
        chat_state = self.tmp / "t9_chat_state.json"
        chat_state.write_text(
            json.dumps({
                "triggered": {
                    "fp-chat-1": {
                        "status": "pending",
                        "workspace": str(ws),
                        "card": "T91",
                        "reviewer": "glm",
                        "reviewer_id": "glm",
                        "reviewer_family": "GLM",
                        "source": "tkhb-primary",
                        "executor_families": ["Google"],
                        "requested_mode": "chat",
                        "mode": "chat",
                    }
                }
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        p_fail_chat = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--fail", "--fp", "fp-chat-1", "--error", "chat 429",
                "--config", str(cfg_multi),
                "--state-path", str(chat_state), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_fail_chat.returncode, 0, msg=p_fail_chat.stdout + p_fail_chat.stderr)
        sugs_chat = json.loads(p_fail_chat.stdout)["suggested_recovery"]
        self.assertEqual(len(sugs_chat), 2, msg=sugs_chat)
        self.assertIn("--mode prompt", sugs_chat[0])
        self.assertIn("--fallback-source zhipu-direct", sugs_chat[0])
        self.assertIn("--mode chat", sugs_chat[1])
        self.assertIn("--next-reviewer", sugs_chat[1])

    def test_markdown_parity_between_core_and_trigger_review(self) -> None:
        """Core handoff_lib and trigger_review must agree (0 rows) on unclosed 4-bt, <pre>, and U+00A0 fake close."""
        hl_spec = importlib.util.spec_from_file_location("handoff_lib_t9_parity", str(CORE_ASSETS_DIR / "handoff_lib.py"))
        assert hl_spec and hl_spec.loader
        hl_mod = importlib.util.module_from_spec(hl_spec)
        sys.modules["handoff_lib_t9_parity"] = hl_mod
        hl_spec.loader.exec_module(hl_mod)

        cases = [
            (
                "unclosed_4bt",
                "````markdown\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】\n",
            ),
            (
                "raw_pre",
                "<pre>\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】\n</pre>\n",
            ),
            (
                "nbsp_fake_close",
                "```markdown\n示例\n```\u00a0\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】\n```\n",
            ),
        ]
        for label, hidden_row in cases:
            card_text = (
                f"# T92 {label}\n> 依赖：无\n> 产物类型：分析建模　复核要求：跨家族　成品给谁看：内部\n"
                "> 指定复核助手：CodeReviewer\n\n"
                "## 进度回写\n- 状态：🟡待复核\n"
                "- 执行方：工具【CLI】/ 模型【Gemini 4 Neon】/ 家族【Google】\n"
                f"{hidden_row}\n"
                "## 📋 独立复核方提示词\n```text\n请冷读复核。\n```\n"
            )
            core_fams = hl_mod.extract_card_role_families(card_text, "reviewer")
            self.assertEqual(core_fams, set(), msg=f"core {label} leaked {core_fams}")

            # Note: unclosed_4bt swallows the review prompt too, so only run trigger_review dry-run on raw_pre & nbsp_fake_close
            if label != "unclosed_4bt":
                ws = self.make_workspace(card_id="T92", card_text=card_text)
                p_dry = self.run_script(
                    TRIGGER_SCRIPT,
                    [
                        "--workspace", str(ws), "--card", "T92",
                        "--mode", "mcp-lock", "--dry-run",
                        "--config", str(self.config_path),
                    ],
                )
                self.assertEqual(p_dry.returncode, 0, msg=f"{label}: {p_dry.stdout}\n{p_dry.stderr}")
                out = json.loads(p_dry.stdout)
                self.assertEqual(out["existing_reviewer_rows"], [], msg=f"trigger_review {label}: {out}")
            else:
                import importlib.util as _iu2
                tr_spec = _iu2.spec_from_file_location("tr_t9_parity", str(TRIGGER_SCRIPT))
                assert tr_spec and tr_spec.loader
                tr_mod = _iu2.module_from_spec(tr_spec)
                tr_spec.loader.exec_module(tr_mod)
                self.assertEqual(tr_mod.extract_progress_reviewer_rows(card_text), [])

    def test_recovery_ambiguous_names_preverify_and_literal_quoting(self) -> None:
        """Ambiguous fallback names (primary/99/--quiet/dup) use index; invalid family skipped; shell literal safe."""
        ws = self.make_workspace(card_id="T93")
        state_path = self.tmp / "t9_r2_rec_state.json"
        lock_dir = self.tmp / "t9_r2_rec_locks"

        # 1. Ambiguous fallback names: primary, 99, --quiet, and duplicate primary name -> all suggest index 0 & replay OK
        for amb_name in ("primary", "99", "--quiet", "tkhb-primary"):
            cfg_amb = self.tmp / f"cfg_amb_{abs(hash(amb_name))}.json"
            cfg_amb.write_text(
                json.dumps({
                    "version": 2,
                    "code_order": ["glm"],
                    "prose_order": ["glm"],
                    "assistants": {
                        "glm": {
                            "name": "@GLM",
                            "family": "GLM",
                            "source": "tkhb-primary",
                            "prompt_fallback": {"agent": "codex", "model": "glm-5.3", "source": "tkhb-primary"},
                            "fallbacks": [
                                {"source": amb_name, "agent": "codex", "model": "glm-5.3"},
                            ],
                        },
                    },
                }, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            st_p = self.tmp / f"st_amb_{abs(hash(amb_name))}.json"
            p_l = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "T93", "--reviewer", "glm",
                    "--mode", "mcp-lock", "--config", str(cfg_amb),
                    "--state-path", str(st_p), "--lock-dir", str(lock_dir),
                ],
            )
            self.assertEqual(p_l.returncode, 0, msg=p_l.stdout + p_l.stderr)
            fp = json.loads(p_l.stdout)["fp"]
            p_f = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--fail", "--fp", fp, "--error", "429",
                    "--config", str(cfg_amb),
                    "--state-path", str(st_p), "--lock-dir", str(lock_dir),
                ],
            )
            self.assertEqual(p_f.returncode, 0, msg=p_f.stdout + p_f.stderr)
            d_f = json.loads(p_f.stdout)
            self.assertEqual(len(d_f["suggested_recovery"]), 1, msg=d_f)
            self.assertIn("--fallback-source 0", d_f["suggested_recovery"][0], msg=d_f)
            argv0 = d_f["suggested_recovery_argv"][0]
            self.assertEqual(argv0[argv0.index("--fallback-source") + 1], "0")

            # Replay structured argv into --dry-run -> MUST select fallback_index == 0, NOT primary!
            replay_args = argv0[2:] + ["--dry-run", "--config", str(cfg_amb)]
            p_rep = self.run_script(TRIGGER_SCRIPT, replay_args)
            self.assertEqual(p_rep.returncode, 0, msg=f"amb={amb_name}: {p_rep.stdout}\n{p_rep.stderr}")
            d_rep = json.loads(p_rep.stdout)
            self.assertTrue(d_rep["fallback_source_used"], msg=f"amb={amb_name}: {d_rep}")
            self.assertEqual(d_rep["fallback_index"], 0, msg=f"amb={amb_name}: {d_rep}")

        # 2. Pre-verification skips fallback[0] whose model collides with executor family (Google) and suggests fallback[1]
        cfg_skip = self.tmp / "cfg_skip_bad_fb.json"
        cfg_skip.write_text(
            json.dumps({
                "version": 2,
                "code_order": ["glm"],
                "prose_order": ["glm"],
                "assistants": {
                    "glm": {
                        "name": "@GLM",
                        "family": "GLM",
                        "source": "tkhb-primary",
                        "prompt_fallback": {"agent": "codex", "model": "glm-5.3", "source": "tkhb-primary"},
                        "fallbacks": [
                            {"source": "bad-google-fb", "agent": "antigravity", "model": "gemini-4-neon"},
                            {"source": "good-glm-fb", "agent": "codex", "model": "glm-5.3"},
                        ],
                    },
                },
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        p_l2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T93", "--reviewer", "glm",
                "--mode", "mcp-lock", "--config", str(cfg_skip),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_l2.returncode, 0, msg=p_l2.stdout + p_l2.stderr)
        fp2 = json.loads(p_l2.stdout)["fp"]
        p_v2 = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--void", fp2, "--reason", "429",
                "--config", str(cfg_skip),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_v2.returncode, 0, msg=p_v2.stdout + p_v2.stderr)
        d_v2 = json.loads(p_v2.stdout)
        self.assertEqual(len(d_v2["suggested_recovery"]), 1, msg=d_v2)
        self.assertIn("--fallback-source good-glm-fb", d_v2["suggested_recovery"][0])

        # 3. Literal-safe quoting for test$env:MOCK (no PowerShell expandable string) + exact argv round-trip
        lit_src = "test$env:MOCK"
        cfg_lit = self.tmp / "cfg_lit.json"
        cfg_lit.write_text(
            json.dumps({
                "version": 2,
                "code_order": ["glm"],
                "prose_order": ["glm"],
                "assistants": {
                    "glm": {
                        "name": "@GLM",
                        "family": "GLM",
                        "source": "tkhb-primary",
                        "prompt_fallback": {"agent": "codex", "model": "glm-5.3", "source": "tkhb-primary"},
                        "fallbacks": [
                            {"source": lit_src, "agent": "codex", "model": "glm-5.3"},
                        ],
                    },
                },
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        st_lit = self.tmp / "st_lit.json"
        p_ll = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T93", "--reviewer", "glm",
                "--mode", "mcp-lock", "--config", str(cfg_lit),
                "--state-path", str(st_lit), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_ll.returncode, 0, msg=p_ll.stdout + p_ll.stderr)
        fp_lit = json.loads(p_ll.stdout)["fp"]
        p_fl = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--fail", "--fp", fp_lit, "--error", "429",
                "--config", str(cfg_lit),
                "--state-path", str(st_lit), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_fl.returncode, 0, msg=p_fl.stdout + p_fl.stderr)
        d_fl = json.loads(p_fl.stdout)
        cmd_lit = d_fl["suggested_recovery"][0]
        argv_lit = d_fl["suggested_recovery_argv"][0]
        self.assertIn(f"'{lit_src}'", cmd_lit, msg=cmd_lit)
        self.assertNotIn(f'"{lit_src}"', cmd_lit, msg=cmd_lit)
        self.assertEqual(argv_lit[argv_lit.index("--fallback-source") + 1], lit_src)
        # Replay structured argv into --dry-run
        p_rep_lit = self.run_script(TRIGGER_SCRIPT, argv_lit[2:] + ["--dry-run", "--config", str(cfg_lit)])
        self.assertEqual(p_rep_lit.returncode, 0, msg=p_rep_lit.stdout + p_rep_lit.stderr)
        self.assertEqual(json.loads(p_rep_lit.stdout)["source"], lit_src)

        if os.name == "nt":
            ps_exe = shutil.which("pwsh") or shutil.which("powershell")
            if ps_exe:
                ps_check = (
                    "$s=[Console]::In.ReadToEnd();"
                    "$t=$null;$e=$null;"
                    "$ast=[System.Management.Automation.Language.Parser]::ParseInput($s,[ref]$t,[ref]$e);"
                    "$exp=@($ast.FindAll({$args[0] -is [System.Management.Automation.Language.ExpandableStringExpressionAst] -or $args[0] -is [System.Management.Automation.Language.VariableExpressionAst]},$true)).Count;"
                    "$cmd=$ast.FindAll({$args[0] -is [System.Management.Automation.Language.CommandAst]},$true)[0];"
                    "$el=$cmd.CommandElements[-1];"
                    "[PSCustomObject]@{errors=$e.Count;exp=$exp;type=$el.GetType().Name;val=$el.Value}|ConvertTo-Json -Compress"
                )
                p_ps = subprocess.run(
                    [ps_exe, "-NoProfile", "-Command", ps_check],
                    input=cmd_lit,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(p_ps.returncode, 0, msg=p_ps.stderr)
                ps_res = json.loads(p_ps.stdout)
                self.assertEqual(ps_res["errors"], 0, msg=ps_res)
                self.assertEqual(ps_res["exp"], 0, msg=ps_res)
                self.assertEqual(ps_res["type"], "StringConstantExpressionAst", msg=ps_res)
                self.assertEqual(ps_res["val"], lit_src, msg=ps_res)

    def test_fail_void_lock_ownership_and_race_safety(self) -> None:
        """Old --fail/--void lacking ownership proof MUST preserve a new round's lock, and cleanup runs inside ledger tx."""
        import importlib.util as _iu
        tr_spec = _iu.spec_from_file_location("tr_t9_lock_race", str(TRIGGER_SCRIPT))
        assert tr_spec and tr_spec.loader
        tr_mod = _iu.module_from_spec(tr_spec)
        tr_spec.loader.exec_module(tr_mod)

        ws = self.make_workspace(card_id="T94")
        state_path = self.tmp / "t9_r2_race_state.json"
        lock_dir = self.tmp / "t9_r2_race_locks"

        # 1. Obtain real fp & new-round lock via --mode mcp-lock
        p_new = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws), "--card", "T94",
                "--mode", "mcp-lock", "--config", str(self.config_path),
                "--state-path", str(state_path), "--lock-dir", str(lock_dir),
            ],
        )
        self.assertEqual(p_new.returncode, 0, msg=p_new.stdout + p_new.stderr)
        d_new = json.loads(p_new.stdout)
        fp = d_new["fp"]
        lock_file = Path(d_new["lock_file"])
        self.assertTrue(lock_file.is_file())
        new_meta = json.loads(lock_file.read_text(encoding="utf-8"))
        self.assertTrue(bool(new_meta.get("lock_token")))
        self.assertTrue(bool(new_meta.get("client_ref")))

        # 2. Direct ownership guard: missing or mismatched client_ref / lock_token MUST preserve new lock
        self.assertFalse(
            tr_mod.remove_lock_if_matches(lock_file, expected_fp=fp, allow_legacy_tokenless=True),
            "missing ownership proof must NEVER remove a new round's tokenized lock",
        )
        self.assertFalse(
            tr_mod.remove_lock_if_matches(
                lock_file,
                expected_fp=fp,
                expected_client_ref="review-T94-old-00000000",
                expected_lock_token="deadbeef" * 3,
                allow_legacy_tokenless=True,
            ),
            "mismatched client_ref/lock_token must NEVER remove a new round's lock",
        )
        self.assertTrue(lock_file.is_file())

        # 3. End-to-end: legacy pending record (lacking client_ref/lock_token) + new tokenized lock on disk -> --fail & --void preserve new lock
        for op_args in (
            ["--fail", "--fp", fp, "--error", "stale fail"],
            ["--void", fp, "--reason", "stale void"],
        ):
            st_iso = self.tmp / f"st_iso_{op_args[0].lstrip('-')}.json"
            st_iso.write_text(
                json.dumps({
                    "triggered": {
                        fp: {
                            "status": "pending",
                            "workspace": str(ws),
                            "card": "T94",
                            "reviewer": "codereviewer",
                            "reviewer_family": "OpenAI",
                            "executor_families": ["Google"],
                        }
                    }
                }, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            p_op = self.run_script(
                TRIGGER_SCRIPT,
                [*op_args, "--config", str(self.config_path), "--state-path", str(st_iso), "--lock-dir", str(lock_dir)],
            )
            self.assertEqual(p_op.returncode, 0, msg=p_op.stdout + p_op.stderr)
            d_op = json.loads(p_op.stdout)
            self.assertFalse(d_op["lock_removed"], msg=f"{op_args} removed foreign tokenized lock: {d_op}")
            self.assertTrue(lock_file.is_file(), msg=f"{op_args} deleted new round's lock!")

        # 4. Deterministic interleaving: --fail / --void cleanup executes inside update_ledger_atomic while ledger lock is held
        for mode_name in ("fail", "void"):
            st_race = self.tmp / f"st_race_{mode_name}.json"
            lk_race = self.tmp / f"lk_race_{mode_name}"
            lk_race.mkdir(parents=True, exist_ok=True)
            st_race.write_text(
                json.dumps({
                    "triggered": {
                        fp: {
                            "status": "pending",
                            "workspace": str(ws),
                            "card": "T94",
                            "client_ref": "review-T94-old-11111111",
                            "lock_token": "111111112222222233333333",
                            "reviewer": "codereviewer",
                            "reviewer_family": "OpenAI",
                            "executor_families": ["Google"],
                        }
                    }
                }, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            orig_ula = tr_mod.update_ledger_atomic
            ledger_lock_held_during_cleanup: list[bool] = []
            orig_rm = tr_mod.remove_lock_if_matches

            def _spy_rm(*a, **kw) -> bool:
                ledger_lock_held_during_cleanup.append(Path(f"{st_race}.lock").exists())
                return orig_rm(*a, **kw)

            def _hooked_ula(sp: Path, mut, *, after_commit=None):
                res = orig_ula(sp, mut, after_commit=after_commit)
                # Right after old tx releases ledger lock, immediately insert a new --mode mcp-lock claim for same fp!
                p_reclaim = self.run_script(
                    TRIGGER_SCRIPT,
                    [
                        "--workspace", str(ws), "--card", "T94",
                        "--mode", "mcp-lock", "--config", str(self.config_path),
                        "--state-path", str(st_race), "--lock-dir", str(lk_race),
                    ],
                )
                self.assertEqual(p_reclaim.returncode, 0, msg=p_reclaim.stdout + p_reclaim.stderr)
                self.assertEqual(json.loads(p_reclaim.stdout)["action"], "LOCKED_FOR_MCP")
                return res

            ns = argparse.Namespace(
                fp=fp,
                void=fp,
                error="old fail",
                reason="old void",
                config=str(self.config_path),
                workspace=str(ws),
                card="T94",
            )
            tr_mod.update_ledger_atomic = _hooked_ula
            tr_mod.remove_lock_if_matches = _spy_rm
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc_h = tr_mod.handle_fail(ns, st_race, lk_race) if mode_name == "fail" else tr_mod.handle_void(ns, st_race, lk_race)
                self.assertEqual(rc_h, 0)
                out_h = json.loads(buf.getvalue())
            finally:
                tr_mod.update_ledger_atomic = orig_ula
                tr_mod.remove_lock_if_matches = orig_rm

            self.assertTrue(ledger_lock_held_during_cleanup, msg=f"{mode_name} did not invoke lock cleanup inside tx")
            self.assertTrue(all(ledger_lock_held_during_cleanup), msg=f"{mode_name} cleaned lock outside ledger lock!")
            self.assertFalse(out_h["lock_removed"], msg=f"{mode_name} must not report removing new lock: {out_h}")
            # New round's record is pending AND its lock is still intact on disk!
            final_rec = json.loads(st_race.read_text(encoding="utf-8"))["triggered"][fp]
            self.assertEqual(final_rec["status"], "pending")
            self.assertTrue((lk_race / f"review_{fp}.lock").is_file(), msg=f"{mode_name} lost new round's lock!")

    def test_unclosed_html_comment_parity_between_core_and_trigger_review(self) -> None:
        """Core handoff_lib and trigger_review must agree on unclosed `<!--` for reviewer rows & prompt fences."""
        hl_spec = importlib.util.spec_from_file_location("handoff_lib_t9_r3_parity", str(CORE_ASSETS_DIR / "handoff_lib.py"))
        assert hl_spec and hl_spec.loader
        hl_mod = importlib.util.module_from_spec(hl_spec)
        sys.modules["handoff_lib_t9_r3_parity"] = hl_mod
        hl_spec.loader.exec_module(hl_mod)

        tr_spec = importlib.util.spec_from_file_location("tr_t9_r3_parity", str(TRIGGER_SCRIPT))
        assert tr_spec and tr_spec.loader
        tr_mod = importlib.util.module_from_spec(tr_spec)
        tr_spec.loader.exec_module(tr_mod)

        # 1. Unclosed `<!--` before sole reviewer row (standalone and inline) -> 0 rows on BOTH sides
        for label, hidden_row in (
            (
                "standalone_unclosed_comment",
                "<!--\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-12-31】\n",
            ),
            (
                "inline_unclosed_comment",
                "<!-- - 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】/ 日期【2026-12-31】\n",
            ),
        ):
            card_rev = (
                f"# T95 {label}\n> 依赖：无\n> 产物类型：分析建模　复核要求：跨家族　成品给谁看：内部\n"
                "> 指定复核助手：CodeReviewer\n\n"
                "## 进度回写\n- 状态：🟡待复核\n"
                "- 执行方：工具【CLI】/ 模型【Gemini 4 Neon】/ 家族【Google】\n"
                f"{hidden_row}"
            )
            self.assertEqual(hl_mod.extract_card_role_families(card_rev, "reviewer"), set(), msg=label)
            self.assertEqual(tr_mod.extract_progress_reviewer_rows(card_rev), [], msg=label)

        # 2. Unclosed `<!--` after review prompt heading followed by closed non-empty fence:
        # core rejects fence in A005 AND trigger_review dry-run blocks on comment/fence ambiguity!
        card_pf = (
            "# T95 prompt_unclosed_comment\n> 依赖：无\n> 产物类型：分析建模　复核要求：跨家族　成品给谁看：内部\n"
            "> 指定复核助手：CodeReviewer\n\n"
            "## 进度回写\n- 状态：🟡待复核\n"
            "- 执行方：工具【CLI】/ 模型【Gemini 4 Neon】/ 家族【Google】\n\n"
            "## 📋 执行方提示词\n```text\n合法执行\n```\n\n"
            "## 📋 独立复核方提示词\n<!--\n```text\n未闭合注释内的假围栏\n```\n"
        )
        self.assertEqual(
            hl_mod.find_prompt_sections_without_fence(card_pf),
            ["📋 独立复核方提示词"],
        )
        ws_pf = self.make_workspace(card_id="T95", card_text=card_pf)
        p_pf = self.run_script(
            TRIGGER_SCRIPT,
            [
                "--workspace", str(ws_pf), "--card", "T95",
                "--mode", "mcp-lock", "--dry-run",
                "--config", str(self.config_path),
            ],
        )
        self.assertNotEqual(p_pf.returncode, 0, msg="trigger_review must block unclosed comment crossing fence")
        self.assertIn("HTML 注释歧义", p_pf.stdout + p_pf.stderr)

        # 3. Positive parity controls: valid row before unclosed `<!--`, trailing `<!--`, escaped `\<!--`, blockquote `> <!--`
        for label, row_block in (
            ("before_unclosed", "- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】\n<!-- note\n"),
            ("trailing_unclosed", "- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】 <!-- note\n"),
            ("escaped_open", "说明 \\<!-- 字面量\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】\n"),
            ("blockquote_scoped", "> <!--\n- 二审复核方：工具【CLI】/ 模型【GPT-6】/ 家族【OpenAI】\n"),
        ):
            card_pos = (
                f"# T95 {label}\n> 依赖：无\n> 产物类型：分析建模\n\n"
                "## 进度回写\n- 状态：🟡待复核\n"
                "- 执行方：工具【CLI】/ 模型【Gemini 4 Neon】/ 家族【Google】\n"
                f"{row_block}"
            )
            self.assertEqual(hl_mod.extract_card_role_families(card_pos, "reviewer"), {"OpenAI"}, msg=label)
            tr_rows = tr_mod.extract_progress_reviewer_rows(card_pos)
            self.assertEqual(len(tr_rows), 1, msg=f"{label}: {tr_rows}")
            self.assertEqual(tr_rows[0]["families"], ["OpenAI"], msg=f"{label}: {tr_rows}")

    def test_same_fp_cross_round_ownership_and_interleavings(self) -> None:
        """All 3 cross-round interleavings preserve new round's (status, client_ref, lock_token, lock file)."""
        import importlib.util as _iu
        import threading

        tr_spec = _iu.spec_from_file_location("tr_t9_r3_race", str(TRIGGER_SCRIPT))
        assert tr_spec and tr_spec.loader
        tr_mod = _iu.module_from_spec(tr_spec)
        tr_spec.loader.exec_module(tr_mod)

        ws = self.make_workspace(card_id="T96")

        def _claim_mcp(st_p: Path, lk_d: Path) -> dict:
            p = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--workspace", str(ws), "--card", "T96",
                    "--mode", "mcp-lock", "--config", str(self.config_path),
                    "--state-path", str(st_p), "--lock-dir", str(lk_d),
                ],
            )
            self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
            d = json.loads(p.stdout)
            self.assertEqual(d["action"], "LOCKED_FOR_MCP")
            self.assertTrue(bool(d.get("client_ref")))
            self.assertTrue(bool(d.get("lock_token")))
            self.assertIn(f"--client-ref {d['client_ref']}", d["commit_hint"])
            self.assertIn(f"--lock-token {d['lock_token']}", d["commit_hint"])
            self.assertIn(f"--client-ref {d['client_ref']}", d["fail_hint"])
            self.assertIn(f"--lock-token {d['lock_token']}", d["fail_hint"])
            return d

        def _assert_round_intact(st_p: Path, lk_d: Path, fp: str, exp_cref: str, exp_tok: str, ctx: str) -> None:
            ledger = json.loads(st_p.read_text(encoding="utf-8"))["triggered"][fp]
            self.assertEqual(ledger["status"], "pending", msg=f"{ctx}: ledger={ledger}")
            self.assertEqual(ledger["client_ref"], exp_cref, msg=f"{ctx}: ledger={ledger}")
            self.assertEqual(ledger["lock_token"], exp_tok, msg=f"{ctx}: ledger={ledger}")
            lf = lk_d / f"review_{fp}.lock"
            self.assertTrue(lf.is_file(), msg=f"{ctx}: lock file vanished!")
            lmeta = json.loads(lf.read_text(encoding="utf-8"))
            self.assertEqual(lmeta.get("fp"), fp, msg=f"{ctx}: lock={lmeta}")
            self.assertEqual(lmeta.get("client_ref"), exp_cref, msg=f"{ctx}: lock={lmeta}")
            self.assertEqual(lmeta.get("lock_token"), exp_tok, msg=f"{ctx}: lock={lmeta}")

        # ------------------------------------------------------------------
        # Interleaving 1: Old --fail / --void / --commit arrives first, pauses BEFORE acquiring ledger lock;
        # meanwhile Round 1 ends and Round 2 re-claims same fp -> old request MUST fail-closed & keep Round 2 intact!
        # ------------------------------------------------------------------
        for op_name in ("fail", "void", "commit"):
            st1 = self.tmp / f"r3_il1_{op_name}.json"
            lk1 = self.tmp / f"r3_il1_{op_name}_locks"
            r1 = _claim_mcp(st1, lk1)
            fp = r1["fp"]
            r1_cref, r1_tok = r1["client_ref"], r1["lock_token"]

            r2_holder: dict = {}
            orig_ula = tr_mod.update_ledger_atomic

            def _pause_before_lock_ula(sp: Path, mut, *, after_commit=None, on_error=None):
                # While stale op is paused before acquiring <state_path>.lock, end R1 & re-claim R2!
                p_end = self.run_script(
                    TRIGGER_SCRIPT,
                    [
                        "--void", fp, "--reason", "superseded-r1",
                        "--client-ref", r1_cref, "--lock-token", r1_tok,
                        "--config", str(self.config_path),
                        "--state-path", str(st1), "--lock-dir", str(lk1),
                    ],
                )
                self.assertEqual(p_end.returncode, 0, msg=p_end.stdout + p_end.stderr)
                r2_holder.update(_claim_mcp(st1, lk1))
                return orig_ula(sp, mut, after_commit=after_commit, on_error=on_error)

            ns = argparse.Namespace(
                fp=fp,
                void=fp,
                error="stale-r1-fail",
                reason="stale-r1-void",
                session_key="codex:stale-r1-session",
                client_ref=r1_cref,
                lock_token=r1_tok,
                config=str(self.config_path),
                workspace=str(ws),
                card="T96",
            )
            tr_mod.update_ledger_atomic = _pause_before_lock_ula
            try:
                with self.assertRaises(SystemExit) as cm:
                    if op_name == "fail":
                        tr_mod.handle_fail(ns, st1, lk1)
                    elif op_name == "void":
                        tr_mod.handle_void(ns, st1, lk1)
                    else:
                        tr_mod.handle_commit(ns, st1, lk1)
                self.assertIn("轮次归属不匹配", str(cm.exception))
            finally:
                tr_mod.update_ledger_atomic = orig_ula

            self.assertNotEqual(r2_holder["client_ref"], r1_cref)
            self.assertNotEqual(r2_holder["lock_token"], r1_tok)
            _assert_round_intact(st1, lk1, fp, r2_holder["client_ref"], r2_holder["lock_token"], f"IL1-{op_name}")

            # Verify CLI rejects empty --client-ref and wrong --lock-token, then accepts valid R2 proof
            p_empty = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--fail", "--fp", fp, "--client-ref", "  ", "--error", "bad",
                    "--config", str(self.config_path), "--state-path", str(st1), "--lock-dir", str(lk1),
                ],
            )
            self.assertNotEqual(p_empty.returncode, 0)
            p_ok = self.run_script(
                TRIGGER_SCRIPT,
                [
                    "--commit", "--fp", fp,
                    "--client-ref", r2_holder["client_ref"],
                    "--lock-token", r2_holder["lock_token"],
                    "--session-key", f"codex:r2-{op_name}",
                    "--config", str(self.config_path), "--state-path", str(st1), "--lock-dir", str(lk1),
                ],
            )
            self.assertEqual(p_ok.returncode, 0, msg=p_ok.stdout + p_ok.stderr)
            self.assertTrue(json.loads(p_ok.stdout)["lock_removed"])

        # ------------------------------------------------------------------
        # Interleaving 2: --reconcile Part 2 stale-snapshot race (after failure AND after voided)
        # ------------------------------------------------------------------
        for end_mode in ("failure", "voided"):
            st2 = self.tmp / f"r3_il2_{end_mode}.json"
            lk2 = self.tmp / f"r3_il2_{end_mode}_locks"
            r1 = _claim_mcp(st2, lk2)
            fp = r1["fp"]
            end_args = (
                ["--fail", "--fp", fp, "--error", "r1-fail"]
                if end_mode == "failure"
                else ["--void", fp, "--reason", "r1-void"]
            )
            p_e = self.run_script(
                TRIGGER_SCRIPT,
                [*end_args, "--config", str(self.config_path), "--state-path", str(st2), "--lock-dir", str(lk2)],
            )
            self.assertEqual(p_e.returncode, 0, msg=p_e.stdout + p_e.stderr)

            # Hook _load_state_strict_for_reconcile: on the 2nd call (Part 2), prove <state_path>.lock is held
            # and launch a concurrent thread attempting to re-claim same fp right after Part 2 reads the ledger!
            orig_load_strict = tr_mod._load_state_strict_for_reconcile
            call_count = [0]
            part2_lock_held = [False]
            reclaim_result: dict = {}
            reclaim_thread_holder: list[threading.Thread] = []

            def _hooked_load_strict(sp: Path):
                call_count[0] += 1
                res = orig_load_strict(sp)
                if call_count[0] == 2:
                    part2_lock_held[0] = Path(f"{sp}.lock").exists()

                    def _bg_reclaim() -> None:
                        reclaim_result.update(_claim_mcp(st2, lk2))

                    t = threading.Thread(target=_bg_reclaim, daemon=True)
                    t.start()
                    reclaim_thread_holder.append(t)
                    time.sleep(0.08)
                return res

            ns_rec = argparse.Namespace(
                fp=fp,
                lease_sec=120,
                force_reconcile=False,
                port=4970,
                config=str(self.config_path),
                mirasim_cmd=None,
            )
            tr_mod._load_state_strict_for_reconcile = _hooked_load_strict
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc_rec = tr_mod.handle_reconcile(ns_rec, st2, lk2)
                self.assertEqual(rc_rec, 0)
                rec_out = json.loads(buf.getvalue())
            finally:
                tr_mod._load_state_strict_for_reconcile = orig_load_strict

            self.assertEqual(len(reclaim_thread_holder), 1)
            reclaim_thread_holder[0].join(timeout=15)
            self.assertFalse(reclaim_thread_holder[0].is_alive(), msg=f"IL2-{end_mode}: reclaim thread hung")
            self.assertTrue(part2_lock_held[0], msg=f"IL2-{end_mode}: Part 2 did NOT hold <state_path>.lock!")
            self.assertEqual(rec_out["reclaimed_orphan_locks"], [], msg=f"IL2-{end_mode}: {rec_out}")
            _assert_round_intact(st2, lk2, fp, reclaim_result["client_ref"], reclaim_result["lock_token"], f"IL2-{end_mode}")

        # ------------------------------------------------------------------
        # Interleaving 3a & 3b: Old prompt dispatch returns late (success OR failure) after R1 ended & R2 re-claimed
        # ------------------------------------------------------------------
        for late_outcome in ("success", "failure"):
            st3 = self.tmp / f"r3_il3_{late_outcome}.json"
            lk3 = self.tmp / f"r3_il3_{late_outcome}_locks"
            r2_box: dict = {}
            orig_resolve_cmd = tr_mod.resolve_mirasim_cmd
            orig_dispatch_prompt = tr_mod.dispatch_via_prompt

            def _fake_dispatch_prompt(mcmd, port, ws_p, timeout, quiet, prompt_msg, chosen):
                # Find R1's fp & identity from ledger, end R1, and re-claim R2 while old dispatch is in flight!
                cur_trig = json.loads(st3.read_text(encoding="utf-8"))["triggered"]
                self.assertEqual(len(cur_trig), 1)
                fp_cur, rec1 = next(iter(cur_trig.items()))
                p_v = self.run_script(
                    TRIGGER_SCRIPT,
                    [
                        "--void", fp_cur, "--reason", f"ended-mid-dispatch-{late_outcome}",
                        "--client-ref", rec1["client_ref"], "--lock-token", rec1["lock_token"],
                        "--config", str(self.config_path),
                        "--state-path", str(st3), "--lock-dir", str(lk3),
                    ],
                )
                self.assertEqual(p_v.returncode, 0, msg=p_v.stdout + p_v.stderr)
                r2_box.update(_claim_mcp(st3, lk3))
                if late_outcome == "success":
                    return True, {"sessionKey": "codex:late-old-r1"}
                return False, {"error": "late-old-r1-failure"}

            tr_mod.resolve_mirasim_cmd = lambda _override=None: ["mock-mirasim"]
            tr_mod.dispatch_via_prompt = _fake_dispatch_prompt
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    argv_run = [
                        "--workspace", str(ws), "--card", "T96",
                        "--mode", "prompt", "--skip-check",
                        "--config", str(self.config_path),
                        "--state-path", str(st3), "--lock-dir", str(lk3),
                    ]
                    if late_outcome == "success":
                        rc_old = tr_mod.main(argv_run)
                        self.assertEqual(rc_old, 1)
                        out_old = json.loads(buf.getvalue())
                        self.assertEqual(out_old["action"], "ROUND_SUPERSEDED")
                        self.assertFalse(out_old["ok"])
                    else:
                        with self.assertRaises(SystemExit):
                            tr_mod.main(argv_run)
            finally:
                tr_mod.resolve_mirasim_cmd = orig_resolve_cmd
                tr_mod.dispatch_via_prompt = orig_dispatch_prompt

            _assert_round_intact(
                st3, lk3, r2_box["fp"], r2_box["client_ref"], r2_box["lock_token"], f"IL3-{late_outcome}"
            )

        # ------------------------------------------------------------------
        # Interleaving 3c: Old dispatch interrupted; exit cleanup pauses (i) after identity check before unlink
        # AND (ii) before acquiring ledger lock -> neither can delete R2's lock!
        # ------------------------------------------------------------------
        for pause_point in ("mid_unlink", "before_lock"):
            st3c = self.tmp / f"r3_il3c_{pause_point}.json"
            lk3c = self.tmp / f"r3_il3c_{pause_point}_locks"
            r2_box3c: dict = {}
            bg_threads: list[threading.Thread] = []
            lock_held_at_unlink = [False]
            orig_resolve_cmd = tr_mod.resolve_mirasim_cmd
            orig_dispatch_prompt = tr_mod.dispatch_via_prompt
            orig_unlink = tr_mod._unlink_with_retry
            orig_rel = tr_mod.release_lock_safely

            def _end_and_reclaim_sync() -> None:
                cur_trig = json.loads(st3c.read_text(encoding="utf-8"))["triggered"]
                fp_cur, rec1 = next(iter(cur_trig.items()))
                p_v = self.run_script(
                    TRIGGER_SCRIPT,
                    [
                        "--void", fp_cur, "--reason", f"interrupt-{pause_point}",
                        "--client-ref", rec1["client_ref"], "--lock-token", rec1["lock_token"],
                        "--config", str(self.config_path),
                        "--state-path", str(st3c), "--lock-dir", str(lk3c),
                    ],
                )
                self.assertEqual(p_v.returncode, 0, msg=p_v.stdout + p_v.stderr)
                r2_box3c.update(_claim_mcp(st3c, lk3c))

            def _interrupt_dispatch(*_a, **_kw):
                raise RuntimeError(f"simulated interrupt ({pause_point})")

            def _hooked_unlink(path: Path, attempts: int = 40, delay_sec: float = 0.005) -> bool:
                if path.parent == lk3c and path.name.startswith("review_"):
                    lock_held_at_unlink[0] = Path(f"{st3c}.lock").exists()
                    t = threading.Thread(target=_end_and_reclaim_sync, daemon=True)
                    t.start()
                    bg_threads.append(t)
                    time.sleep(0.08)
                return orig_unlink(path, attempts=attempts, delay_sec=delay_sec)

            def _hooked_release(*a, **kw):
                _end_and_reclaim_sync()
                return orig_rel(*a, **kw)

            tr_mod.resolve_mirasim_cmd = lambda _override=None: ["mock-mirasim"]
            tr_mod.dispatch_via_prompt = _interrupt_dispatch
            if pause_point == "mid_unlink":
                tr_mod._unlink_with_retry = _hooked_unlink
            else:
                tr_mod.release_lock_safely = _hooked_release
            try:
                with self.assertRaises(RuntimeError):
                    tr_mod.main([
                        "--workspace", str(ws), "--card", "T96",
                        "--mode", "prompt", "--skip-check",
                        "--config", str(self.config_path),
                        "--state-path", str(st3c), "--lock-dir", str(lk3c),
                    ])
            finally:
                tr_mod.resolve_mirasim_cmd = orig_resolve_cmd
                tr_mod.dispatch_via_prompt = orig_dispatch_prompt
                tr_mod._unlink_with_retry = orig_unlink
                tr_mod.release_lock_safely = orig_rel

            for t in bg_threads:
                t.join(timeout=15)
                self.assertFalse(t.is_alive(), msg=f"IL3c-{pause_point}: bg thread hung")
            if pause_point == "mid_unlink":
                self.assertTrue(lock_held_at_unlink[0], "release_lock_safely MUST hold <state_path>.lock during unlink!")
            _assert_round_intact(
                st3c, lk3c, r2_box3c["fp"], r2_box3c["client_ref"], r2_box3c["lock_token"], f"IL3c-{pause_point}"
            )


if __name__ == "__main__":
    unittest.main()
