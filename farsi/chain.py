# D:\Python\farsi\chain.py
"""Discourse-aware request planner that delegates execution to orchestra.

Orchestra owns the shared board, approval gates, experience weights and
subprocess execution, so this layer does not duplicate them. It splits a request
into relation-labelled clauses, hands the full request to orchestra, then judges
the finished task from artifacts. Every print flushes so the approval prompt and
progress reach the console before the child process writes.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from agent.config import get_logger
from agent.errors import AgentError

from . import discourse, router, selfcheck

log = get_logger("farsi.chain")

PYDIR = Path(r"D:\Python")
DEFAULT_TIMEOUT = 900.0


def decompose(text: str) -> dict:
    result = router.plan(text)
    for step in result["steps"]:
        found = discourse.relations(step["args"].get("text", ""))
        step["relation"] = found[0]["relation"] if found else ""
    return result


def plan_preview(text: str) -> dict:
    plan = decompose(text)
    return {"request": text, "verdict": plan["verdict"],
            "steps": plan["steps"], "unsupported": plan["unsupported"],
            "clauses": plan.get("clauses", []), "executor": "orchestra"}


def latest_task_id():
    try:
        return selfcheck.last_task_id()
    except (AgentError, OSError):
        return None


def should_check(before, after) -> bool:
    return after is not None and after != before


def run_via_orchestra(request: str, *, auto_yes: bool,
                      timeout: float) -> dict:
    argv = [sys.executable, "-m", "orchestra", "run", request]
    if auto_yes:
        argv.append("--yes")
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        done = subprocess.run(argv, cwd=str(PYDIR), env=env,
                              timeout=float(timeout))
    except subprocess.TimeoutExpired as exc:
        raise AgentError("زمان اجرای orchestra تمام شد") from exc
    except OSError as exc:
        raise AgentError(f"اجرای orchestra ممکن نشد: {exc}") from exc
    return {"executor": "orchestra", "exit_code": int(done.returncode),
            "auto_yes": bool(auto_yes)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="farsi.chain", description="شکستن درخواست، اجرا با orchestra، سنجش نتیجه"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="پیش‌نمایش شکستن درخواست")
    plan.add_argument("text")
    run = sub.add_parser("run", help="اجرا و سپس خودسنجی")
    run.add_argument("text")
    run.add_argument("--yes", action="store_true",
                     help="تأیید خودکارِ کارهای پرخطر")
    run.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)

    try:
        if args.command == "plan":
            print(json.dumps(plan_preview(args.text), ensure_ascii=False, indent=2),
                  flush=True)
            return 0
        preview = plan_preview(args.text)
        print(json.dumps(preview, ensure_ascii=False, indent=2), flush=True)
        if preview["verdict"] == "empty":
            print("درخواستی برای اجرا نیست.", flush=True)
            return 1
        before = latest_task_id()
        result = run_via_orchestra(args.text, auto_yes=args.yes,
                                   timeout=args.timeout)
        after = latest_task_id()
        if should_check(before, after):
            result["selfcheck"] = selfcheck.check(after)
        else:
            result["selfcheck"] = {
                "verdict": "no-task",
                "reasons": ["کارِ تازه‌ای ثبت نشد؛ چیزی برای سنجش نبود"]}
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        verdict = result["selfcheck"].get("verdict")
        return 0 if verdict in ("verified", "unfinished") else 1
    except (AgentError, OSError) as exc:
        print("توقف:", exc, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())