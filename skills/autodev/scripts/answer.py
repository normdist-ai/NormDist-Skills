#!/usr/bin/env python3
"""answer.py - IDE 提问应答器（PM 代表用户回答 IDE 的澄清问题）。

场景（2026-08-26 23:37 张老师提出）：
  IDE 执行复杂任务遇到歧义会提问，然后停住等回答。外部看像卡死，
  实际是在等人。此时需要回答问题推动继续，而不是 fail 重派。

判定与处置（三级链路）：
  1. detect: 从 opencode.db (SQLite) 读 session 最后一条 assistant 文本，
     命中提问特征且以 ？/? 结尾 -> waiting_question
  2. answer: 组装上下文（任务卡+最后问题+提问次数）-> 让 LLM 生成回答
     -> opencode run --session <id> "回答" 续会话推进
  3. escalate: 同一任务提问次数 >= MAX_QUESTIONS(3) -> 不再自动回答,
     升级 L3 心跳卡片（继续回答会偏离任务本意，该由人来定夺）

与 activity.py 分工：
  activity 判断「还在干活吗」（diff+心跳）
  answer 处理「停下来等回答」（session 文本+续会话）
  两者互补：waiting_question 状态下 stalled 判定豁免（不是卡死）
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from log import info, warn, error  # noqa: WPS433

OPENCODE_DB = Path.home() / ".local/share/opencode/opencode.db"
OPENCODE_CLI = "/home/tony/.local/bin/opencode"

# 提问特征（中英），IDE 结尾带问号的等待
QUESTION_MARKERS = (
    "请告诉我", "请确认", "请选择", "是否", "需要我", "要不要",
    "你希望", "请问", "先了解", "需要了解", "需要知道", "需要明确",
    "还不清楚", "请提供", "请补充", "无法确定", "取决于",
    "tell me", "should i", "do you want", "need to know",
    "which ", "would you like", "clarify", "what task", "which task",
)
# 等待状态文件: ~/.hermes/.autodev/answers/<task_id>.json
AUTODEV_DIR = Path(os.environ.get("AUTODEV_HOME",
                     str(Path.home() / ".hermes" / ".autodev")))
ANSWERS_DIR = AUTODEV_DIR / "answers"
MAX_QUESTIONS = int(os.environ.get("AUTODEV_MAX_ANSWERS", "3"))


def detect_question(session_id: str) -> dict:
    """读 session 最后一条 assistant 文本，判断是否在等回答。

    返回: {"waiting": bool, "question": str, "session_id": str}
    """
    if not OPENCODE_DB.exists():
        return {"waiting": False, "question": "", "reason": "no_db"}

    db = sqlite3.connect(f"file:{OPENCODE_DB}?mode=ro", uri=True)
    try:
        cur = db.cursor()
        cur.execute(
            """SELECT p.data FROM part p
               WHERE p.session_id = ? AND json_extract(p.data, '$.type') = 'text'
               ORDER BY p.time_created DESC LIMIT 20""",
            (session_id,),
        )
        rows = cur.fetchall()
    finally:
        db.close()

    for (raw,) in rows:
        d = json.loads(raw)
        txt = (d.get("text") or "").strip()
        if not txt:
            continue
        low = txt.lower()
        # 最后一条有效文本以问号结尾 且 命中提问特征 -> waiting
        ends_q = txt.rstrip().endswith(("？", "?")) or "？" in txt[-80:]
        has_marker = any(m in low for m in QUESTION_MARKERS)
        if ends_q and has_marker:
            return {"waiting": True, "question": txt, "session_id": session_id}
        # 最后一条文本没有问号 -> 不在等待
        return {"waiting": False, "question": "", "session_id": session_id}
    return {"waiting": False, "question": "", "session_id": session_id}


def _load_state(task_id: str) -> dict:
    p = ANSWERS_DIR / f"{task_id}.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_state(task_id: str, st: dict) -> None:
    ANSWERS_DIR.mkdir(parents=True, exist_ok=True)
    (ANSWERS_DIR / f"{task_id}.json").write_text(
        json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def answer_once(task_id: str, session_id: str, question: str,
                context: str = "", model: str = "") -> dict:
    """回答一次。answer_source 三级: task_card > default > escalate。

    回答策略（不入库的朴素原则）:
      优先从任务卡上下文找答案（验收标准/任务描述已写清的），
      找不到用默认推进原则（按任务卡执行，选最贴近验收标准的路径），
      超过 MAX_QUESTIONS 次升级 L3。
    """
    st = _load_state(task_id)
    count = st.get("count", 0) + 1

    if count > MAX_QUESTIONS:
        return {"ok": False, "escalate": True,
                "reason": f"提问超过{MAX_QUESTIONS}次，需人工定夺",
                "count": count}

    # 回答文本: 默认推进原则
    reply = (
        f"（PM 自动应答，第{count}次）请按任务卡执行，不要等待人工确认："
        f"优先满足任务卡的验收标准；如仍有歧义，选择最贴近验收标准的方案继续，"
        f"并把你的假设写入任务卡备注。任务上下文：{context[:600]}"
    )

    # 异步发射：应答是新的 opencode run（可能跑几分钟），
    # 不阻塞监控主循环。后台起进程，结果落 answers/<task>.reply.log
    ANSWERS_DIR.mkdir(parents=True, exist_ok=True)
    logf = ANSWERS_DIR / f"{task_id}.reply.log"
    cmd = [OPENCODE_CLI, "run",
           "--session", session_id,
           "--format", "json", "--auto", reply]
    if model:
        cmd += ["--model", model]
    with open(logf, "w") as lf:
        subprocess.Popen(cmd, stdout=lf, stderr=lf,
                         start_new_session=True)
    answered = True  # 发射成功即算本轮处置完成，下轮 check 看效果

    st.update({"count": count, "last_session": session_id,
               "last_question": question[:300],
               "last_answered_at": time.time(), "last_ok": answered})
    _save_state(task_id, st)
    return {"ok": answered, "escalate": False, "count": count,
            "reply_head": reply[:80]}


def check(project: str, task_id: str, session_id: str | None = None,
          context: str = "", remediate: bool = False) -> dict:
    """入口: 检测+可选应答。monitor 每轮调用。"""
    # session 来源: 参数 > activity 心跳里记录的 session_id
    if not session_id:
        from activity import read_activity
        hbs = read_activity(project, task_id)
        for hb in reversed(hbs):
            sid = hb.get("detail", "")
            if isinstance(sid, str) and sid.startswith("ses_"):
                session_id = sid
                break
    if not session_id:
        return {"waiting": False, "reason": "no_session"}

    d = detect_question(session_id)
    if not d["waiting"]:
        return d

    info(project, "ANSWER", f"{task_id} IDE在等回答: {d['question'][:80]}")
    if remediate:
        return answer_once(task_id, session_id, d["question"], context)
    return d


def _cli():
    import argparse
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    d = sub.add_parser("detect"); d.add_argument("--session", required=True)
    a = sub.add_parser("answer")
    a.add_argument("--project"); a.add_argument("--id")
    a.add_argument("--session", required=True)
    a.add_argument("--context", default="")
    c = sub.add_parser("check")
    c.add_argument("--project"); c.add_argument("--id")
    c.add_argument("--session", default=None)
    c.add_argument("--context", default="")
    c.add_argument("--remediate", action="store_true")
    args = ap.parse_args()
    if args.cmd == "detect":
        print(json.dumps(detect_question(args.session), ensure_ascii=False))
    elif args.cmd == "answer":
        print(json.dumps(answer_once(args.id, args.session, "",
                                      args.context), ensure_ascii=False))
    elif args.cmd == "check":
        print(json.dumps(check(args.project, args.id, args.session,
                               args.context, args.remediate),
                         ensure_ascii=False))
    else:
        ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
