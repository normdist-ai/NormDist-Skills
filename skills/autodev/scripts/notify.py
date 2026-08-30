#!/usr/bin/env python3
"""AutoDev 飞书通知 — 按标准项目管理流程，每个任务只发关键节点通知。

通知格式:
  【AutoDev】项目状态报告
  报告时间：2026-08-26 11:20:00
  项目名称：fallback
  任务编号：TSK-20260826-001
  任务名称：添加自动回退功能
  任务描述：允许用户通过...
  执行人员：Hermes
  工作状态：开始

状态枚举: 创建 / 开始 / 暂停 / 变更 / 取消 / 完成 / 异常
关键节点: 创建 → 开始 → [暂停|变更|取消] → 完成/异常

用法:
  from notify import notify

  # 创建任务
  notify("fallback", "TSK-20260826-001", "添加自动回退功能",
         "允许用户通过 Fallback-All 模型将所有可用模型加入回退链路",
         "创建", actor="Hermes")

  # 开始执行
  notify("fallback", "TSK-20260826-001", "添加自动回退功能",
         "允许用户通过 Fallback-All 模型将所有可用模型加入回退链路",
         "开始", actor="opencode")

  # 完成
  notify("fallback", "TSK-20260826-001", "添加自动回退功能",
         "允许用户通过 Fallback-All 模型将所有可用模型加入回退链路",
         "完成", actor="opencode")

环境变量:
  AUTODEV_NOTIFY_CHAT_ID  — 飞书 chat_id
  AUTODEV_NOTIFY_ENABLE   — 开关, 设为 0 关闭通知
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from log import info as _log_info  # noqa: E402

CHAT_ID_DEFAULT = "oc_95db5285b0d971bead24b48f2eef28d6"


def _read_card_fields(project: str, task_id: str) -> tuple[str, str]:
    """从任务卡片 .md 提取（标题, 描述）。标题=首个 '# ' 行去编号；描述='## 任务描述'段下首行。"""
    if not task_id:
        return "", ""
    fpath = Path.home() / ".hermes" / ".autodev" / "projects" / project / "tasks" / f"{task_id}.md"
    if not fpath.exists():
        return "", ""
    try:
        text = fpath.read_text(encoding="utf-8")
    except OSError:
        return "", ""
    title = ""
    for line in text.splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
            # 去掉 "T-xxxx: " 编号前缀
            if ":" in title and task_id in title.split(":")[0]:
                title = title.split(":", 1)[1].strip()
            break
    desc = ""
    m = re.search(r"## 任务描述\s*\n(.+)", text)
    if m:
        desc = m.group(1).strip()
    return title, desc


# 模块级去重：同项目 + 同任务 ID + 同状态只发一次
_NOTIFY_CACHE: dict[tuple[str, str], str] = {}


def _read_env() -> tuple[str, str]:
    APP_ID = APP_SECRET = ""
    env_path = Path.home() / ".hermes" / ".env"
    if not env_path.exists():
        return APP_ID, APP_SECRET
    for line in env_path.read_text().splitlines():
        line = line.strip().rstrip("\r")
        if line.startswith("FEISHU_APP_ID="):
            APP_ID = line.split("=", 1)[1]
        elif line.startswith("FEISHU_APP_SECRET="):
            APP_SECRET = line.split("=", 1)[1]
    return APP_ID, APP_SECRET


def _get_token() -> str | None:
    APP_ID, APP_SECRET = _read_env()
    if not APP_ID or not APP_SECRET:
        return None
    url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
    data = json.dumps({"app_id": APP_ID, "app_secret": APP_SECRET}).encode()
    try:
        resp = json.loads(urllib.request.urlopen(
            urllib.request.Request(url, data=data,
                                   headers={"Content-Type": "application/json"}),
            timeout=10
        ).read().decode())
        return resp.get("tenant_access_token")
    except Exception:
        return None


def _build_markdown_post(text: str) -> str:
    """构造飞书 post 类型消息的 content（markdown 富文本）。

    为什么不用 msg_type=text：text 是纯文本，`##`/`>` 原样显示不渲染。
    飞书渲染 markdown 必须用 post 类型 + md 元素（与 Hermes feishu adapter
    `_build_outbound_payload` 同构，2026-08-30 实测确认）。"""
    return json.dumps({"zh_cn": {"content": [[{"tag": "md", "text": text}]]}},
                      ensure_ascii=False)


def _build_markdown_post_segments(segments: list) -> str:
    """构造分段 post content（E 方案，2026-08-30 10:15 实测生效）。

    **为什么必须分段**：单个 md 元素内的 `\\n\\n` 空行会被飞书渲染器折叠，
    段与段之间没有可见间距（张老师 10:07 报"没有空行分隔内容"的根因）。
    必须用 post 的原生分段结构——每段一个 md 元素（content 数组每项=一行），
    段间再插一个空行元素（全角空格 `　`）撑出段落间距。

    注意：单个 md 元素**内部**的 `\\n` 仍产生正常换行（引用块多行、项目信息
    多行都靠它），只是元素**之间**的空行不起作用。

    Args:
        segments: 段落文本列表，每项是一整段（段内可含 \\n 换行，但不要 \\n\\n）
    """
    rows = []
    for i, para in enumerate(segments):
        if i > 0:
            rows.append([{"tag": "md", "text": "　"}])  # 段间空行元素
        rows.append([{"tag": "md", "text": para}])
    return json.dumps({"zh_cn": {"content": rows}}, ensure_ascii=False)


def _send_text(chat_id: str, text: str, token: str,
               segments: list | None = None) -> bool:
    """发送消息。优先 post（markdown 渲染），失败回退 text（纯文本保底）。

    Args:
        segments: 分段列表（E 方案）。给定时 post 走原生分段结构以获得真段落
            间距；不给定时按单 md 元素发送。两种模式的 text 参数都作为
            纯文本降级内容与日志口径，必须传入。
    """
    url = f"https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=chat_id"
    post_err = ""
    post_content = (_build_markdown_post_segments(segments) if segments
                    else _build_markdown_post(text))
    for msg_type, content in (
        ("post", post_content),
        ("text", json.dumps({"text": text}, ensure_ascii=False)),
    ):
        payload = {
            "receive_id": chat_id,
            "msg_type": msg_type,
            "content": content,
        }
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                },
            )
            resp = json.loads(urllib.request.urlopen(req, timeout=10).read().decode())
        except Exception:
            return False
        if resp.get("code") == 0:
            # post 成功=markdown 已渲染；回退到 text 说明样式丢失，记日志便于发现
            if msg_type == "text":
                print(f"[NOTIFY] ⚠️ post 被飞书拒绝({post_err})，已降级纯文本，"
                      f"markdown 样式未渲染")
            return True
        # code!=0：记录失败原因后继续尝试下一通道
        post_err = f"code={resp.get('code')}, msg={str(resp.get('msg', ''))[:80]}"
        print(f"[NOTIFY] {msg_type} 发送失败: {post_err}")
    return False


def _enabled() -> bool:
    val = os.getenv("AUTODEV_NOTIFY_ENABLE", "1")
    return val not in ("0", "false", "False")


def send_digest(project: str, text: str, chat_id: str = "",
                segments: list | None = None) -> bool:
    """监控周期简报（张老师 2026-08-27 12:40 需求）：无任务级去重，直接发。
    内容二态：一切正常 / 异常清单。daemon 按配置间隔调用。

    P0-G (2026-08-29 22:04 张老师发现): 发送必打日志。此前 send_digest 完全
    无日志，"发没发、发了几条"日志里查不到——简报被默认值 bug 静默关掉整
    4 天(08-26~29 共 0 条)都没人发现。现在成功/失败都留痕。

    segments (2026-08-30 v1.7.6 E 方案): 给定时 post 走原生分段结构——
    单 md 元素内的空行会被飞书折叠，段间间距必须靠 post 的分段 + 空行元素。
    text 参数始终保留：既是纯文本降级内容，也是日志口径（行数/字符数）。"""
    if not _enabled():
        return False
    if not chat_id:
        chat_id = os.getenv("AUTODEV_NOTIFY_CHAT_ID", CHAT_ID_DEFAULT)
    token = _get_token()
    if not token:
        _log_info(project, "NOTIFY", "简报发送失败(无token)")
        return False
    ok = _send_text(chat_id, text, token, segments=segments)
    first_line = text.splitlines()[0] if text else ""
    head = first_line[:40].replace("\n", " ")
    _log_info(project, "NOTIFY",
              f"{'已发送' if ok else '发送失败'}: {head} "
              f"({len(text.splitlines())}行/{len(text)}字符)")
    return ok


def notify(project: str, task_id: str, task_name: str, task_description: str,
           status: str, actor: str = "Hermes",
           chat_id: str = "", force: bool = False) -> bool:
    """发送结构化状态通知。

    签名顺序：project → task_id → task_name → task_description → status → actor
    与飞书消息字段顺序对应，方便调用方按位置传参。

    Args:
        project: 项目名称
        task_id: 任务编号（如 TSK-20260826-001）
        task_name: 任务名称
        task_description: 任务描述
        status: 工作状态（创建/开始/暂停/变更/取消/完成/异常）
        actor: 执行人员（Hermes / OpenCode / Pi Agent）
        chat_id: 飞书 chat_id（可选）
        force: 跳过去重强制发送。🔴 关键事件（红灯锁激活/安灯升级/daemon
            死亡）必须传 True——2026-08-29 20:09 事故：红灯锁激活但 notify
            去重把安灯升级压掉（"dispatch_exception 安灯升级"同任务同状态
            已发），用户看不到拉灯。去重只该压"重复的常规状态"，绝不能
            压"产线停线"这种一票直达事件。
    """
    if not _enabled():
        _log_info(project, "NOTIFY",
                  f"通知已禁用(AUTODEV_NOTIFY_ENABLE=0): {task_id} {task_name} [{status}]")
        return False

    # 智能回填：调用方未传标题/描述时，从任务卡片取真值（任务名称全程不变，
    # 生命周期变化只体现在「工作状态」字段——张老师 2026-08-26 规范）
    if task_id and (not task_name or not task_description):
        card_title, card_desc = _read_card_fields(project, task_id)
        if not task_name:
            task_name = card_title or task_id
        if not task_description:
            task_description = card_desc or task_name

    # 去重（跨进程）：同项目 + 同任务 ID + 同状态只发一次
    dedup_path = Path.home() / ".hermes" / ".autodev" / "notify_dedup.json"
    dedup_key = f"{project}/{task_id}/{status}"
    try:
        disk = json.loads(dedup_path.read_text()) if dedup_path.exists() else {}
    except (json.JSONDecodeError, OSError):
        disk = {}
    if not force and (disk.get(dedup_key) == "sent" or _NOTIFY_CACHE.get((project, task_id)) == status):
        _log_info(project, "NOTIFY",
                  f"去重抑制(同任务同状态已发): {task_id} {task_name} [{status}]")
        return False
    _NOTIFY_CACHE[(project, task_id)] = status

    if not chat_id:
        chat_id = os.getenv("AUTODEV_NOTIFY_CHAT_ID", CHAT_ID_DEFAULT)
    token = _get_token()
    if not token:
        _log_info(project, "NOTIFY",
                  f"发送失败(无token): {task_id} {task_name} [{status}]")
        return False

    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    lines = [
        "【AutoDev】项目状态报告",
        "",
        f"报告时间：{ts}",
        f"项目名称：{project}",
        "",
        f"任务编号：{task_id}",
        f"任务名称：{task_name}",
        f"执行人员：{actor}",
        f"工作状态：{status}",
        "",
        f"任务描述：{task_description}",
    ]

    msg = "\n".join(lines)
    ok = _send_text(chat_id, msg, token)
    # 消息全文入日志 — 日志是唯一完整账本，飞书消息必可在此审计
    full = msg.replace("\n", " | ")
    _log_info(project, "NOTIFY",
              ("已发送" if ok else "发送失败") + f": {full}")
    if ok:
        disk[dedup_key] = "sent"
        try:
            dedup_path.write_text(json.dumps(disk, ensure_ascii=False, indent=1))
        except OSError:
            pass
    return ok
