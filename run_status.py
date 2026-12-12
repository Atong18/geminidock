"""Shared Gemini App queue, progress, and stop receipts."""
from __future__ import annotations

import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


STOP_MESSAGE = 'Gemini App 出问题,已停工;修好后再重派'
UNMOUNTED_MESSAGE = 'Gemini App 没连这个目录,请先在设置中关联父目录'
PAUSE_FILE = 'gemini-app-paused'
# 依据: 任务书规定同类问题半小时内不重复告警。
FAILURE_STREAK = 3  # 依据: 池内最近三件同类失败即停派。
STORE_WORDS = re.compile(r'写店|(?!上店(?:工具|代码|测试))上店|写回店|改价|(?<![/{,])tts_cli|店铺接口', re.I)
# 依据: 沿用派前检查对否定短语的 20 字匹配边界。
NEGATED = re.compile(r'(?:⛔|禁止|禁|不许|不要|不能|别|勿)[^。；，,\n]{0,20}')


def read_text(path):
    try:
        return path.read_text(errors='replace')
    except OSError:
        return ''


def read_json(path):
    try:
        value = json.loads(read_text(path))
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def write_json(path, value):
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False) + '\n')
    tmp.replace(path)


def queue_info(run):
    return read_json(run / 'gemini-app-queue.json')


def queue_position(queued_at, pid, slots, waiting):
    """Position among live App contenders, ordered by queue entry and PID."""
    ahead = set()
    for file in waiting.glob('*/meta.json'):
        try:
            other = int(file.parent.name)
            record = read_json(file)
            if record.get('engine') == 'gemini-app' and (waiting.parent / 'codex-wait' / str(other)).is_file():
                os.kill(other, 0)
                if (record['queued_at'], other) < (queued_at, pid):
                    ahead.add(other)
        except (OSError, ValueError, KeyError):
            continue
    for slot in slots.glob('*/'):
        try:
            other = int(read_text(slot / 'pid'))
            os.kill(other, 0)
            path = read_text(slot / 'run').strip()
            if not path:
                continue
            record = queue_info(Path(path))
            if record.get('status') == 'queued' and (record['queued_at'], other) < (queued_at, pid):
                ahead.add(other)
        except (OSError, ValueError, KeyError):
            continue
    return 1 + len(ahead)


def snapshot(root, *, workspace=False):
    """Take a metadata snapshot, including removals and same-size edits."""
    if root is None:
        return {}
    result = {}
    for directory, dirs, files in os.walk(root):
        if workspace:
            dirs[:] = [name for name in dirs if name not in
                       {'.git', '.gemini-task', 'node_modules', '.venv', '__pycache__'}]
        for name in dirs + files:
            if name in {'.git', '.alive'}:
                continue
            path = Path(directory) / name
            try:
                st = path.lstat()
            except OSError:
                continue
            result[str(path.relative_to(root))] = (st.st_mtime_ns, st.st_size, st.st_ino)
    return result


def task_dir(run):
    value = read_text(run / 'gemini-task-dir').strip()
    return Path(value) if value else None


def saved_result(run):
    """Prefer the App's current file over the copy made during wrapper shutdown."""
    folder = task_dir(run)
    return (read_text(folder / 'result.md') if folder else '') or read_text(run / 'result.md')


def has_done(result):
    lines = result.rstrip().splitlines()
    return bool(lines and lines[-1].strip('`*_ \t\r') == 'DONE')


def writes_summary(brief, result, events):
    if not STORE_WORDS.search(NEGATED.sub('', brief)):
        return ''
    evidence = []
    heading = re.compile(r'^\s*(?:#+\s*)?(?:\*\*)?(?:已完成的写入|已经写出去的|已写入|已完成写入)(?:\*\*)?\s*[:：]?\s*(.*)$')
    completed = re.compile(r'(?:已(?:成功)?(?:创建|发布|上架|写入|写回|更新|改价|提交|新增)|(?:创建|发布|上架|写入|改价)成功)')
    unrelated = re.compile(r'^(?:无|暂无|未|没有|待|尚未|否|计划)(?:$|[\s，。:：]|[^\d])')
    for source in [result] + [
        str(item.get(key) or '') for event in events
        if event.get('type') == 'item.completed'
        for item in [event.get('item') or {}]
        if item.get('type') in ('agent_message', 'command_execution')
        for key in ('text', 'aggregated_output')
    ]:
        in_section = False
        for line in source.splitlines():
            line = line.strip()
            match = heading.match(line)
            if match:
                in_section = True
                line = match[1].strip()
            elif line.startswith('#') or re.match(r'^(?:验收|没做到的|状态)\s*[:：]', line):
                in_section = False
            entry = line.lstrip('-* ').strip()
            if (entry and entry != 'DONE' and (in_section or completed.search(entry))
                    and not unrelated.match(entry) and entry not in evidence):
                evidence.append(entry)
    body = '\n'.join(f'- {line}' for line in evidence) or '未核到写入,请先现查店里'
    return '## 已完成的写入\n' + body + '\n\n'


def register_outcome(run, failure, route, directory):
    """Keep a locked pool streak across concurrent runs."""
    home = Path.home()
    state = Path(os.environ.get('GEMINI_APP_RUN_STATE_DIR', str(home / '.local/share/gemini-app-kit/state')))
    state.mkdir(parents=True, exist_ok=True)
    ledger = state / 'gemini-app-health.json'
    pause = state / PAUSE_FILE
    with (state / 'gemini-app-health.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = read_json(ledger)
        recent = records.get('recent', [])
        # 删除停工开关表示一次修复；旧连败不计入修复后的新一轮。
        if records.get('paused') and not pause.exists():
            recent = []
            records['paused'] = False
        if failure not in {'repo-unmounted', 'paused', 'lost', 'continue-exhausted', 'needs-attention'} and not any(item[0] == str(run) for item in recent):
            recent = (recent + [[str(run), failure]])[-FAILURE_STREAK:]
        records['recent'] = recent
        if failure and len(recent) == FAILURE_STREAK and all(item[1] == failure for item in recent):
            if not pause.exists():
                write_json(pause, {'reason': failure, 'at': datetime.datetime.now().astimezone().isoformat()})
            records['paused'] = True
        if failure and failure != 'paused':
            print(f'Gemini App 异常记录 · {run} · 类型 {failure} · 目录 {directory}', file=sys.stderr)
        write_json(ledger, records)
