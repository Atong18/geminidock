"""The text contract with Gemini: what we send, and how its answer is parsed.

Gemini cannot see this computer, so files travel inside the message and changes come back as
marked blocks. Every message starts with a task/round marker and every answer must end with the
matching DONE line; that pair is what ties a reply to exactly one task.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .errors import BadRequest

SECTIONS = {
    "background": ("背景", "上下文", "background", "context"),
    "goal": ("目标", "需求", "goal", "objective", "requirements"),
    "scope": ("范围", "修改范围", "scope"),
    "acceptance": ("验收", "验收标准", "acceptance", "acceptance criteria", "怎么算过"),
}
TITLES = {"background": "背景", "goal": "目标", "scope": "范围", "acceptance": "验收标准", "constraints": "约束"}
# Phrases that point at a conversation Gemini never saw.
_DANGLING = re.compile(r"(如上所述|见上文|上面(?:提到|说)的|刚才(?:说|提到|讨论)的?|前面(?:讨论|提到|说)的|之前聊的|as (?:discussed|mentioned) (?:above|earlier|before)|the above (?:discussion|conversation)|like we said)", re.I)

TEMPLATE = """## 背景
项目是什么、现状如何、为什么要做这件事。

## 目标
要实现或修复什么，期望的最终行为。

## 范围
允许改哪些文件，禁止动哪些。

## 验收标准
怎样算完成：具体行为、要通过的测试或命令。
"""


def marker(task_id: str, round_no: int) -> str:
    return f"[GDOCK task={task_id} round={round_no}]"


def done_line(task_id: str, round_no: int) -> str:
    return f"GDOCK-DONE {task_id}#{round_no}"


def parse_brief(text: str) -> dict[str, str]:
    """Split a markdown brief into our sections; unknown headings become constraints."""
    out: dict[str, str] = {}
    current = None
    for line in text.replace("\r\n", "\n").split("\n"):
        m = re.match(r"^#{1,4}\s*(.+?)\s*[:：]?\s*$", line)
        if m:
            title = m.group(1).strip().lower()
            current = next((key for key, names in SECTIONS.items() if any(title == n or title.startswith(n) for n in names)), None)
            if current is None:
                current = "constraints"
                out[current] = (out.get(current, "") + f"\n{m.group(1).strip()}:\n").lstrip("\n")
            continue
        if current:
            out[current] = out.get(current, "") + line + "\n"
    return {k: v.strip() for k, v in out.items() if v.strip()}


def check_brief(brief: dict[str, str]) -> list[str]:
    """Raise if a required section is missing; return warnings for text that needs outside context."""
    missing = [TITLES[k] for k in SECTIONS if not brief.get(k, "").strip()]
    if missing:
        raise BadRequest(f"任务书缺少：{'、'.join(missing)}。Gemini 看不到你和用户的对话，四项都要写全。模板：\n{TEMPLATE}")
    warnings = []
    for key, body in brief.items():
        m = _DANGLING.search(body)
        if m:
            warnings.append(f"「{TITLES.get(key, key)}」里有“{m.group(0)}”，Gemini 看不到那段内容，请直接写明。")
    return warnings


def render_brief(brief: dict[str, str]) -> str:
    return "\n\n".join(f"## {TITLES[k]}\n{brief[k].strip()}" for k in TITLES if brief.get(k, "").strip())


def fence(body: str) -> str:
    longest = max((len(m) for m in re.findall(r"`{3,}", body)), default=3)
    return "`" * max(4, longest + 1)


def file_block(rel: str, body: str) -> str:
    f = fence(body)
    return f"### {rel}\n{f}text\n{body.rstrip(chr(10))}\n{f}"


ANSWER_RULES = """# How to answer
You cannot see or run anything on the user's computer. A local program reads your answer, applies your file changes and runs the checks, then sends you the outcome in this conversation. Do not say that you will do something later: put the complete work in this answer.

Put each item below in its own fenced code block that uses FOUR backticks (five if the content itself contains four) and the language `text`. The first and last line inside the block are the markers.

Change part of an existing file (preferred for small changes). SEARCH must copy the current lines exactly, including indentation, and must match only one place. One block may hold several SEARCH/REPLACE pairs:
````text
@@edit: path/to/file
<<<<<<< SEARCH
old lines
=======
new lines
>>>>>>> REPLACE
@@end
````
Create a file, or replace a whole file:
````text
@@file: path/to/file
full content
@@end
````
Delete a file:
````text
@@delete: path/to/file
@@end
````
Ask for files you need but were not given (one path or glob per line). They are sent to you in the next message; do not guess their content:
````text
@@need
src/example.py
@@end
````
When the work is finished, also add the report, written in the language of the brief:
````text
@@report
status: ok | partial | blocked
结果: what was achieved
改动: files changed and why
验证: how this meets the acceptance criteria
没做完: anything left, or 无
要我接手: decisions the caller must take, or 无
@@end
````
"""


def closing(task_id: str, round_no: int) -> str:
    return f"After everything else, write this as the last line, as plain text outside any block:\n{done_line(task_id, round_no)}"


def first_message(task_id: str, brief: str, project: str, files: str) -> str:
    parts = [
        marker(task_id, 1),
        "You are a coding subagent working on one independent task. This message holds everything you need. Ignore any earlier messages in this conversation.",
        "# Brief\n" + brief,
        "# Project\n" + project,
    ]
    if files:
        parts.append("# Current file contents\n" + files)
    parts += [ANSWER_RULES, closing(task_id, 1)]
    return "\n\n".join(parts) + "\n"


def next_message(task_id: str, round_no: int, body: str) -> str:
    return "\n\n".join([
        marker(task_id, round_no),
        body.strip(),
        "Same task, same answer format (@@edit / @@file / @@delete / @@need / @@report blocks in four-backtick `text` fences).",
        closing(task_id, round_no),
    ]) + "\n"


@dataclass
class Edit:
    path: str
    pairs: list[tuple[str, str]]


@dataclass
class Answer:
    files: dict[str, str] = field(default_factory=dict)
    edits: list[Edit] = field(default_factory=list)
    deletes: list[str] = field(default_factory=list)
    needs: list[str] = field(default_factory=list)
    report: str = ""
    status: str = ""
    problems: list[str] = field(default_factory=list)
    done: bool = False
    prose: str = ""

    @property
    def has_changes(self) -> bool:
        return bool(self.files or self.edits or self.deletes)


_HEAD = re.compile(r"^@@(file|edit|delete):\s*(.+?)\s*$|^@@(need|report)\s*$")


def _parse_pairs(path: str, lines: list[str], problems: list[str]) -> list[tuple[str, str]]:
    pairs, search, replace, where = [], [], [], None
    for line in lines:
        mark = line.rstrip()
        if mark == "<<<<<<< SEARCH" and where is None:
            search, replace, where = [], [], "search"
        elif mark == "=======" and where == "search":
            where = "replace"
        elif mark == ">>>>>>> REPLACE" and where == "replace":
            pairs.append(("\n".join(search), "\n".join(replace)))
            where = None
        elif where == "search":
            search.append(line)
        elif where == "replace":
            replace.append(line)
        elif line.strip():
            problems.append(f"@@edit {path}: unexpected text outside SEARCH/REPLACE: {line[:80]!r}")
            return []
    if where is not None:
        problems.append(f"@@edit {path}: a SEARCH/REPLACE pair is not closed")
        return []
    if not pairs:
        problems.append(f"@@edit {path}: no SEARCH/REPLACE pair found")
    return pairs


def parse_answer(segments: list[tuple[str, str]], task_id: str, round_no: int) -> Answer:
    ans = Answer()
    final = done_line(task_id, round_no)
    prose = []
    for kind, body in segments:
        if kind == "text":
            # It must end a line: "…#1" is not "…#10", and a sentence about the line is not the line.
            end = re.search(rf"(?:^|\s){re.escape(final)}[ \t]*$", body, re.M)
            if end:
                ans.done = True
                body = (body[:end.start()] + body[end.end():]).strip()
            if body:
                prose.append(body)
            continue
        ans.done = False  # whatever came before this block was not the end
        lines = body.split("\n")
        pos = 0
        while pos < len(lines):
            m = _HEAD.match(lines[pos])
            if not m:
                if lines[pos].strip() == final:
                    ans.done = True
                pos += 1
                continue
            op, path = (m.group(1) or m.group(3)), (m.group(2) or "").strip("`\"' ")
            end = next((n for n in range(pos + 1, len(lines)) if lines[n].rstrip() == "@@end"), None)
            if end is None:
                ans.problems.append(f"@@{op} {path}: block has no @@end, it was probably cut off".replace("  ", " "))
                break
            inner = lines[pos + 1:end]
            if op == "file":
                ans.files[path] = "\n".join(inner) + ("\n" if inner else "")
            elif op == "edit":
                pairs = _parse_pairs(path, inner, ans.problems)
                if pairs:
                    ans.edits.append(Edit(path, pairs))
            elif op == "delete":
                ans.deletes.append(path)
            elif op == "need":
                ans.needs += [ln.strip().strip("`- ") for ln in inner if ln.strip()]
            elif op == "report":
                ans.report = "\n".join(inner).strip()
                s = re.search(r"^\s*status\s*[:：]\s*(ok|partial|blocked)\b", ans.report, re.I | re.M)
                ans.status = s.group(1).lower() if s else ""
            pos = end + 1
    ans.prose = "\n".join(prose).strip()
    return ans
