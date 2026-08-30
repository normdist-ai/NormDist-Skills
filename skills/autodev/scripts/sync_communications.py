#!/usr/bin/env python3
"""从 Hermes state.db 同步飞书聊天记录到项目沟通记录。

用于 Step 0（需求提炼）自动采集用户最近消息，作为需求卡片的输入来源。

原理:
  直接读 Hermes SQLite state.db（同 Hermes Studio 的机制），
  按 session_id 增量拉取 -> 去重 -> 存到 {project}/communications/YYYY-MM-DD.json

用法:
  sync_communications.py init <project>          # 初始化同步状态
  sync_communications.py sync <project>          # 单次增量同步
  sync_communications.py list <project>          # 列出已有沟通记录
  sync_communications.py start <project>         # 后台持续轮询（每分钟）
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"
STATE_DB = HERMES_HOME / "state.db"
POLL_INTERVAL = 60  # 秒

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error  # noqa: WPS433

# 过滤关键词：只有包含这些词的消息才同步到项目沟通记录
USER_KEYWORDS = {
    "需求", "开发", "实现", "修复", "bug", "优化", "改进",
    "autodev", "自动开发", "开发系统", "任务", "AD", "ADS",
    "部署", "构建", "测试", "验证", "页面", "功能", "特性",
    "改", "加", "新增", "删除", "修改", "问题", "错误",
    "worker", "ide", "opencode", "pi", "codex", "项目",
    "系统", "版本", "升级", "更新", "配置", "api",
    # 常用英文关键词
    "feat", "fix", "add", "remove", "update", "change",
    "implement", "support", "need", "want", "think",
}


def _comm_dir(project: str) -> Path:
    return ROOT / "projects" / project / "communications"


def _comm_file(project: str, date_str: str) -> Path:
    return _comm_dir(project) / f"{date_str}.json"


def _sync_state_file(project: str) -> Path:
    return _comm_dir(project) / ".sync_state.json"


def _load_comm(project: str, date_str: str) -> dict:
    fp = _comm_file(project, date_str)
    if fp.exists():
        try:
            return json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"date": date_str, "created_at": datetime.now().isoformat(), "messages": []}


def _save_comm(project: str, date_str: str, data: dict) -> None:
    fp = _comm_file(project, date_str)
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _dedup_key(m: dict) -> str:
    return f"{m.get('time','')}|{m.get('sender','')}|{m.get('content','')[:80]}"


def _is_genuine_message(content: str, role: str) -> bool:
    """过滤系统/框架插入的脏消息。"""
    c = content.strip()
    if not c or c == "(empty)":
        return False
    # 系统消息
    if c.startswith(("[CONTEXT COMPACTION", "[OUT-OF-BAND", "[SYSTEM", "[context")):
        return False
    if "Please process the tool results above" in c:
        return False
    # 助手内部独白
    if role == "assistant":
        internal_starts = (
            "now i need to ", "now add ", "now the ", "now i'll", "now let's",
            "let me simplify", "let me see", "good. now", "operation interrupted",
            "i'll use the", "let me check", "let me think",
        )
        if c.lower().startswith(internal_starts):
            return False
        if c.startswith("```") or c.startswith("Operation "):
            return False
    return True


def _has_keyword(content: str) -> bool:
    """检查消息是否包含项目相关关键词。"""
    c = content.lower()
    for kw in USER_KEYWORDS:
        if kw.lower() in c:
            return True
    return False


def _get_active_feishu_session(conn: sqlite3.Connection) -> str | None:
    """从 state.db 找到当前活跃的飞书 DM session。"""
    try:
        r = conn.execute(
            "SELECT id FROM sessions "
            "WHERE source='feishu' AND chat_type='dm' AND ended_at IS NULL AND archived=0 "
            "ORDER BY id DESC LIMIT 1",
        ).fetchone()
        return r[0] if r else None
    except Exception:
        return None


def _load_sync_state(project: str) -> dict:
    fp = _sync_state_file(project)
    if fp.exists():
        try:
            return json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"last_id": 0, "session_id": None}


def _save_sync_state(project: str, state: dict) -> None:
    fp = _sync_state_file(project)
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def cmd_init(args: argparse.Namespace) -> int:
    """初始化同步状态。"""
    state = _load_sync_state(args.project)
    _comm_dir(args.project).mkdir(parents=True, exist_ok=True)
    info(args.project, "STEP0", f"沟通记录目录已就绪: {_comm_dir(args.project)}")
    print(json.dumps(state, ensure_ascii=False, indent=2))
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    """单次增量同步。"""
    project = args.project
    state = _load_sync_state(project)
    _comm_dir(project).mkdir(parents=True, exist_ok=True)

    if not STATE_DB.exists():
        error(project, "STEP0", f"state.db 不存在: {STATE_DB}")
        return 1

    try:
        conn = sqlite3.connect(str(STATE_DB))
    except Exception as e:
        error(project, "STEP0", f"state.db 连接失败: {e}")
        return 1

    try:
        sid = _get_active_feishu_session(conn)
        if not sid:
            warn(project, "STEP0", "未找到活跃飞书 session")
            print(json.dumps({"passed": False, "reason": "no active session"}))
            return 1

        # 如果 session 变了，重置 last_id
        if state["session_id"] and state["session_id"] != sid:
            info(project, "STEP0", f"session 切换: {state['session_id'][:12]} → {sid[:12]}")
            state["last_id"] = 0

        last_id = state.get("last_id", 0)
        rows = conn.execute(
            "SELECT id, role, content, timestamp "
            "FROM messages WHERE session_id=? AND role IN ('user','assistant') AND id>? "
            "ORDER BY id",
            (sid, last_id),
        ).fetchall()

        if not rows:
            info(project, "STEP0", f"无新消息 (last_id={last_id})")
            print(json.dumps({"passed": True, "added": 0}))
            return 0

        new_ids = []
        added = 0
        to_write: dict[str, list] = {}

        for r in rows:
            content = (r[2] or "").strip()
            role = r[1]

            if not _is_genuine_message(content, role):
                continue
            if not _has_keyword(content):
                continue

            ts = r[3]
            dt = datetime.fromtimestamp(float(ts)) if ts else datetime.now()
            msg_date = dt.strftime("%Y-%m-%d")
            msg_time = dt.strftime("%H:%M:%S")
            msg_time_iso = f"{msg_date}T{msg_time}"

            sender_name = "用户" if role == "user" else "小美"
            msg = {
                "time": msg_time_iso,
                "sender": role,
                "sender_name": sender_name,
                "content": content,
                "msg_id": r[0],
            }
            new_ids.append(r[0])
            to_write.setdefault(msg_date, []).append(msg)

        for msg_date, msgs in to_write.items():
            data = _load_comm(project, msg_date)
            existing = {_dedup_key(m) for m in data["messages"]}
            for m in msgs:
                if _dedup_key(m) not in existing:
                    data["messages"].append(m)
                    added += 1
            _save_comm(project, msg_date, data)

        if new_ids:
            state["last_id"] = new_ids[-1]
            state["session_id"] = sid
            _save_sync_state(project, state)
            info(project, "STEP0", f"同步完成: +{added} 条消息 (id {new_ids[0]}~{new_ids[-1]})")
        else:
            info(project, "STEP0", "同步完成: 无新有效消息")

        print(json.dumps({
            "passed": True, "added": added,
            "session": sid[:12], "last_id": state["last_id"],
        }))
        return 0

    except Exception as e:
        error(project, "STEP0", f"同步异常: {e}")
        print(json.dumps({"passed": False, "reason": str(e)}))
        return 1
    finally:
        conn.close()


def cmd_list(args: argparse.Namespace) -> int:
    """列出已有沟通记录。"""
    cd = _comm_dir(args.project)
    if not cd.exists():
        print("无沟通记录")
        return 0
    files = sorted(cd.glob("*.json"))
    total = 0
    for fp in files:
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            count = len(data.get("messages", []))
            total += count
            print(f"  {fp.name}  ({count} 条)")
        except Exception:
            print(f"  {fp.name}  (解析失败)")
    print(f"总计: {total} 条消息来自 {len(files)} 天")
    return 0


def _poll_loop(project: str) -> None:
    """后台持续轮询。"""
    info(project, "STEP0", f"后台轮询启动，间隔 {POLL_INTERVAL}s")
    while True:
        try:
            # 模拟 args 调用 cmd_sync
            import argparse
            ns = argparse.Namespace(project=project)
            cmd_sync(ns)
        except Exception as e:
            warn(project, "STEP0", f"轮询异常: {e}")
        time.sleep(POLL_INTERVAL)


def cmd_start(args: argparse.Namespace) -> int:
    """启动后台轮询线程。"""
    t = threading.Thread(
        target=_poll_loop, args=(args.project,),
        daemon=True, name="comm-sync",
    )
    t.start()
    info(args.project, "STEP0", f"后台轮询已启动 (PID={t.ident})")
    print(json.dumps({"passed": True, "project": args.project, "interval": POLL_INTERVAL}))
    # 不退出，保持线程运行
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        info(args.project, "STEP0", "后台轮询停止")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="沟通记录同步（从 state.db 到项目）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init")
    p_init.add_argument("project")

    p_sync = sub.add_parser("sync")
    p_sync.add_argument("project")

    p_list = sub.add_parser("list")
    p_list.add_argument("project")

    p_start = sub.add_parser("start")
    p_start.add_argument("project")

    args = ap.parse_args()
    if args.cmd == "init":
        return cmd_init(args)
    elif args.cmd == "sync":
        return cmd_sync(args)
    elif args.cmd == "list":
        return cmd_list(args)
    elif args.cmd == "start":
        return cmd_start(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())