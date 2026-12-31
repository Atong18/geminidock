"""The text contract with Gemini: what we send, and how its answer is parsed.

In the desktop app Gemini works in a folder the person connected: the message is one sentence that names the
brief in `.gemini-task`, the changes are made in the project itself, and the report is a file (see `folder_message`).

On the web it cannot see this computer, so files travel inside the message and changes come back as marked
blocks. There every message starts with the task's number and every answer must end with the matching line.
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


_ID = r"\d{4}-\d{6}-[0-9a-f]{6}"
# How a message of ours is recognised on the page. The last form was used until December 2026.
_OURS = re.compile(rf"任务 ({_ID})-(\d+)）?：|\.gemini-task/({_ID})/(?:brief|round-(\d+)[\w-]*)\.md|\[GDOCK task=(\S+) round=(\d+)\]")


def whose(text: str) -> tuple[str, int] | None:
    """(task, round) of a message we wrote, or None for anybody else's."""
    m = _OURS.search(text[:600])
    return (m.group(1) or m.group(3) or m.group(5), int(m.group(2) or m.group(4) or m.group(6) or 1)) if m else None


def marker(task_id: str, round_no: int, title: str = "") -> str:
    """How every message begins. The name of the task comes first: Gemini names a conversation after its beginning."""
    return f"{title}（任务 {task_id}-{round_no}）：" if title else f"任务 {task_id}-{round_no}："


def task_title(given: str, goal: str) -> str:
    """The name of a task: what the caller says, or else how the goal begins."""
    text = given.strip() or re.split(r"[，。；：,;:\n]|\. ", goal.strip().lstrip("-*#0123456789.、 "))[0]
    text = re.sub(r"\s+", " ", re.sub(r"[：（）\x00-\x1f]", " ", text)).strip()
    return text if len(text) <= 30 else text[:29].rstrip() + "…"


def done_line(task_id: str, round_no: int) -> str:
    return f"完成 {task_id}-{round_no}"


FILE_TO_RELAY = "geminidock-file:"  # see extension/helper.js


def as_file(message: str, task_id: str, round_no: int) -> tuple[str, str, str]:
    """The same message as one sentence and a file: (what is typed, name of the file, its content)."""
    head, _, body = message.partition("\n\n")
    head = head[:head.index("：") + 1]
    typed = "帮我改一下这个项目，要求和文件都在附件里，按附件里说的格式回答。" if round_no == 1 else "接着上面的来，内容在附件里，还是按原来的格式回答。"
    return head + typed, f"说明-{task_id}-{round_no}.md", body


def folder_message(task_id: str, round_no: int, inside: str = "", file: str = "", title: str = "", mount: str = "") -> str:
    """What is typed in the desktop app. `inside`: where the project is, seen from the connected folder ('' if it is that folder).

    With only the path inside it, Gemini did not always see that the connected folder, `mount`, is meant, and asked to search the computer.
    """
    at = (f"已关联的 {mount} 文件夹里的 " if mount else "") + f"{inside}/" if inside else ""
    where = f"项目在 {inside} 里，只改这个文件夹。" if inside else ""
    title = f"{title}：" if title else ""
    if round_no == 1:
        return f"{title}先看{'' if mount and inside else ' '}{at}.gemini-task/{task_id}/brief.md，按里面写的改这个项目。{where}改完把结果写到同一个文件夹的 report-1.md。"
    return f"{title}再看一下{'' if mount and inside else ' '}{at}.gemini-task/{task_id}/{file}，接着改。{where}改完把结果写到同一个文件夹的 report-{round_no}.md。"


def folder_file(body: str, round_no: int, apply: bool = True, files: list[str] | None = None, note: str = "") -> str:
    """The content of the brief, or of what comes after it, for a Gemini that works in the folder."""
    look = "## 相关文件\n" + "\n".join(f"- {f}" for f in files) + "\n\n" if files else ""
    return body.strip() + "\n\n" + look + (note.strip() + "\n\n" if note else "") + (SHARE if round_no == 1 else "") + delivery(round_no, apply)


SHARE = """## 怎么分工
要不要开子 agent、开几个，由你按这件活来定，不用问。几部分能各查各的、各写各的，分开做更快或者更清楚，就同时开几个；活小，或者前后相连，就自己做完。交给子 agent 时，只给它那一部分的要求和要看的文件。子 agent 改不了本地文件，让它们查资料、读代码、起草，成稿交回来，由你通读、统一、检查后写进去。

"""


def copy_note(project: str, left: list[str]) -> str:
    """Added to the brief if Gemini works on a copy of the project."""
    some = left[:30] + ([f"……共 {len(left)} 个"] if len(left) > 30 else [])
    return (f"## 项目在哪\n你看到的是 `{project}` 的一份工作副本，上面写到那个路径时，指的就是 `.gemini-task` 所在的这个文件夹。做完以后，本地会把你的改动带回原项目。"
            + ("\n\n这些文件没有放进来（密钥类，或者太大），需要的话在结果里说：\n" + "\n".join(f"- {f}" for f in some) if some else ""))


def delivery(round_no: int, apply: bool = True) -> str:
    """The end of every file that `folder_message` points at."""
    how = "直接改项目里的文件。" if apply else "这次不要改动项目里的任何文件，把方案和建议的改法写在结果里。"
    return f"""## 怎么交付
{how}`.git` 和 `.gemini-task` 里别的文件不要动。验收命令由本地来跑，不用你跑。

全部做完以后，在这个文件所在的文件夹里新建 `report-{round_no}.md`，没做完不要建。第一行写状态，三选一：

状态：完成
状态：部分完成
状态：做不了

接着写「## 摘要」，300 字以内：结论、要我决定的事、没做完的，查到的关键事实也放这里。派活的一方通常只看这一段。
再往下写细节：改了哪些文件和原因、怎么对应验收标准。已经写进项目文件的内容不要在这里重抄。
"""


# Headings of what is added to a report here, not by Gemini. A digest keeps these.
ADDED = ("本地验收", "思考强度", "改动文件", "没有带回项目的改动", "说好只出方案，但这些文件变了", "范围之外也有文件变了", "没能恢复的文件")


def digest(result: str, words: int = 1000, own: int = 1500) -> str:
    """What the caller reads of a result: the beginning of Gemini's report, and what was found here. All of it if it is short.

    The caller keeps every word of it in its context to the end of its conversation; the whole text is a file.
    """
    result = re.sub(r"\n+DONE\s*$", "", result).strip()
    if len(result) <= words + 500:
        return result
    theirs, ours = [], []
    for part in re.split(r"(?m)^(?=## )", result):
        heading = part.split("\n", 1)[0][3:].strip() if part.startswith("## ") else ""
        (ours if heading in ADDED else theirs).append(part.strip())
    text = "\n\n".join(p for p in theirs if p)
    if len(text) > words:
        text = text[:words].rstrip() + f"……（报告共 {len(text)} 字，这里只有开头，其余见 result_path）"
    # The end of a failed check says what failed.
    return "\n\n".join([text] + [p if len(p) <= own else f"{p[:own // 3].rstrip()}\n……\n{p[-own * 2 // 3:].lstrip()}" for p in ours])


def report_status(text: str) -> str:
    """'ok', 'partial', 'blocked', or '' if the report does not say."""
    m = re.search(r"^\W*状态\W*(完成|部分完成|做不了)", text, re.M)
    return {"完成": "ok", "部分完成": "partial", "做不了": "blocked"}[m.group(1)] if m else ""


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
结果: what was achieved and the key facts found, in at most 300 words
没做完: anything left, or 无
要我接手: decisions the caller must take, or 无
改动: files changed and why
验证: how this meets the acceptance criteria
@@end
````
"""


def closing(task_id: str, round_no: int) -> str:
    return f"After everything else, write this as the last line, as plain text outside any block:\n{done_line(task_id, round_no)}"


def first_message(task_id: str, brief: str, project: str, files: str, title: str = "") -> str:
    parts = [
        marker(task_id, 1, title) + "帮我改一下这个项目，要求和文件都在下面，和这个对话前面的内容无关。",
        "# Brief\n" + brief,
        "# Project\n" + project,
    ]
    if files:
        parts.append("# Current file contents\n" + files)
    parts += [ANSWER_RULES, closing(task_id, 1)]
    return "\n\n".join(parts) + "\n"


def next_message(task_id: str, round_no: int, body: str, title: str = "") -> str:
    return "\n\n".join([
        marker(task_id, round_no, title) + "接着上面的来。",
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
    final = rf"(?:{re.escape(done_line(task_id, round_no))}|{re.escape(f'GDOCK-DONE {task_id}#{round_no}')})"
    prose = []
    for kind, body in segments:
        if kind == "text":
            # It must end a line: "…#1" is not "…#10", and a sentence about the line is not the line.
            end = re.search(rf"(?:^|\s){final}[ \t]*$", body, re.M)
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
                if re.fullmatch(final, lines[pos].strip()):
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
