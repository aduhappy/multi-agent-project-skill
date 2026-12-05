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

    behavior_file = Path(os.environ["MOCK_BEHAVIOR_FILE"])
    log_file = Path(os.environ["MOCK_LOG_FILE"])
    behavior = json.loads(behavior_file.read_text(encoding="utf-8"))

    args = sys.argv[1:]
    stdin_data = ""
    if "-" in args and not sys.stdin.isatty():
        try:
            stdin_data = sys.stdin.read()
        except Exception:
            stdin_data = ""

    # Log invocation atomically via append
    with open(log_file, "a", encoding="utf-8") as fh:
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
