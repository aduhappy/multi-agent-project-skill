#!/usr/bin/env python3
"""Offline unit and concurrency tests for Mirasim optional extension tools.

All tests execute strictly inside ephemeral `tempfile.TemporaryDirectory` sandboxes using
an injected mock Mirasim CLI (`--mirasim-cmd`). Zero real chat posts, zero real session
windows, and zero touches to user `~/.mirasim/` state ledgers.

Compatible with both `pytest` and Python standard library `unittest`.
"""
from __future__ import annotations

import ast
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PACK_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = PACK_ROOT / "assets" / "mirasim"
TRIGGER_SCRIPT = ASSETS_DIR / "trigger_review.py"
DISPATCH_SCRIPT = ASSETS_DIR / "dispatch_executor.py"
EXAMPLE_CONFIG = ASSETS_DIR / "review-assistants.example.json"
MIRASIM_DOC = PACK_ROOT / "references" / "mirasim.md"


MOCK_CLI_CODE = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    import json
    import os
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

    # Log invocation atomically via append
    with open(log_file, "a", encoding="utf-8", newline="\\n") as fh:
        fh.write(json.dumps({"args": args, "stdin": stdin_data}, ensure_ascii=False) + "\\n")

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

    if cmd[0] == "sessions":
        if behavior.get("sessions_fail"):
            sys.stderr.write("no local access token\\n")
            raise SystemExit(1)
        print(json.dumps(behavior.get("sessions", [])))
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

    def run_script(self, script: Path, extra_args: list[str]) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["MOCK_BEHAVIOR_FILE"] = str(self.behavior_file)
        env["MOCK_LOG_FILE"] = str(self.log_file)
        return subprocess.run(
            [sys.executable, str(script), *extra_args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )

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

    def test_opensource_hygiene_lf_stdlib_and_no_auto_answer(self) -> None:
        import re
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
            self.assertNotIn(b"\r\n", raw, msg=f"CRLF detected in {p}")
            text = raw.decode("utf-8")
            if p.resolve() != Path(__file__).resolve():
                self.assertIsNone(
                    hardcoded_path_re.search(text),
                    msg=f"Hardcoded user path or profile UUID detected in {p}",
                )

        # Verify zero automatic interaction approval and pure stdlib imports in both tools
        stdlib_names = set(sys.stdlib_module_names)
        for script in (TRIGGER_SCRIPT, DISPATCH_SCRIPT):
            src = script.read_text(encoding="utf-8")
            self.assertNotIn('"answer"', src)
            self.assertNotIn("'answer'", src)
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertIn(alias.name.split(".")[0], stdlib_names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertIn(node.module.split(".")[0], stdlib_names)

        # Verify conditional activation doc explicitly requires Mirasim host detection and local state security notice
        doc_text = MIRASIM_DOC.read_text(encoding="utf-8")
        self.assertIn("宿主条件激活门控", doc_text)
        self.assertIn("非 Mirasim", doc_text)
        self.assertIn("本地状态目录安全提示", doc_text)
        self.assertIn("hmac.key", doc_text)


if __name__ == "__main__":
    unittest.main()
