#!/usr/bin/env python3
"""super-memory 维护脚本：初始化、追加、检索、检查。

只用 Python 3 标准库。检索自行遍历文件，不依赖 ripgrep 等外部命令。
"""

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

MEMORY_DIR = ".super-memory"
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", "dist", "build",
    "venv", ".venv", ".idea", ".vscode",
}
SKILL_ROOT = Path(__file__).resolve().parent.parent
ASSETS = SKILL_ROOT / "assets"
INDEX_ENTRY = re.compile(r"^\s*[-*+]\s*\d{4}-\d{2}-\d{2}\s+\S")
ENTRY_DATE = re.compile(r"^(\s*)[-*+]\s*(\d{4}-\d{2}-\d{2})\s+(.*)$")
TOPIC_MENTION = re.compile(r"topic/([A-Za-z0-9_-]+)\.md")
CONCLUSION = re.compile(r"^结论：.*。最后确认 \d{4}-\d{2}-\d{2}。\s*$", re.M)
INDEX_MAX_CHARS = 120
TOPIC_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
SECRET_HINTS = re.compile(
    r"(?:^|[\s（(「\"'])(sk-[A-Za-z0-9]{8,}|ghp_[A-Za-z0-9]{10,}|AKIA[0-9A-Z]{12,})"
    r"|(-----BEGIN [A-Z ]{0,24}PRIVATE KEY-----)"
)


def entry_content(line):
    """索引行去掉项目符号与日期后的内容；不是索引行时返回 None。"""
    match = ENTRY_DATE.match(line)
    return match.group(3).strip() if match else None


def out(message):
    print(message)


def find_root(start=None):
    base = Path(start or Path.cwd()).resolve()
    for cur in (base, *base.parents):
        if (cur / ".git").exists():
            return cur
    return None


def resolve_root(args):
    if getattr(args, "root", None):
        root = Path(args.root).resolve()
        if not root.is_dir():
            raise SystemExit("项目根不存在：%s" % root)
        return root
    root = find_root()
    if root is None:
        raise SystemExit("未找到项目根（向上没有 .git）。请用 --root 指定目录。")
    return root


def mem_dir(root):
    return root / MEMORY_DIR


def _warn_root_mismatch(root, strict=True, explicit=False):
    """记忆不在某处时，指出它实际在哪，避免同一个仓库出现两份。

    strict=False 时只提示不退出；init 用 explicit 判断用户是否显式指定了 --root，
    显式指定视为知情，允许在已有子目录记忆的仓库根再建一份。
    """
    if mem_dir(root).is_dir():
        return
    found = None
    for candidate in (root, *root.parents):
        if candidate != root and (candidate / MEMORY_DIR).is_dir():
            found = candidate
            break
    if found is None and root.is_dir():
        for child in root.iterdir():
            if child.is_dir() and (child / MEMORY_DIR).is_dir():
                found = child
                break
    if found is None:
        return
    message = "记忆目录在 %s，请用 --root 指向它。" % found
    if not strict and explicit:
        out("提示：%s 已有记忆；仍在 %s 下新建一份。" % (found, root))
        return
    if not strict:
        out("提示：%s 已有记忆；在 %s 下新建会与它并存。" % (found, root))
        return
    raise SystemExit(message)


class DecodeError(Exception):
    """目标文件不是可安全解码的 UTF-8 或 UTF-16。"""


def detect_encoding(path):
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return "utf-16"
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"


def detect_newline(text):
    return "\r\n" if "\r\n" in text else "\n"


def read_text(path):
    encoding = detect_encoding(path)
    if encoding is None:
        raise DecodeError(str(path))
    with open(path, "r", encoding=encoding, newline="") as handle:
        return handle.read()


def write_text(path, text, encoding="utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
    try:
        with open(tmp, "w", encoding=encoding, newline="") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def read_normalized(path):
    """结构匹配用：保留原文件不变，只在读取时归一换行。"""
    return read_text(path).replace("\r\n", "\n").replace("\r", "\n")


def write_like(path, text):
    """按目标文件原有的编码与换行写回；新文件用 UTF-8 与 LF。"""
    if path.exists():
        encoding = detect_encoding(path)
        if encoding is None:
            raise DecodeError(str(path))
        newline = detect_newline(read_text(path))
    else:
        encoding, newline = "utf-8", "\n"
    normalized = text.replace("\r\n", "\n")
    if newline != "\n":
        normalized = normalized.replace("\n", newline)
    write_text(path, normalized, encoding=encoding)


ENTRY_TITLES = {"## 项目记忆", "## 项目记忆（super-memory）", "## 项目记忆(super-memory)"}

ENTRY_FILES = ("AGENTS.md", "CLAUDE.md", "GEMINI.md", ".cursorrules",
               ".github/copilot-instructions.md")
REFERENCE_LINE = "@AGENTS.md"


def _run_version(cmd):
    """查一条版本号；任何失败都返回空串，不中断 init。

    参数按列表传，不经 shell 拼接；编码固定 UTF-8，避免 Windows 默认代码页。
    """
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=6,
            encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    text = (result.stdout or result.stderr).strip()
    return text.splitlines()[0].strip() if text else ""


def _os_line():
    system = platform.system()
    machine = platform.machine() or "未知架构"
    if system == "Windows":
        raw = platform.version()
        try:
            build = int(raw.split(".")[-1])
        except (ValueError, IndexError):
            return "Windows（%s），%s" % (raw, machine)
        return "Windows %s（Build %d），%s" % ("11" if build >= 22000 else "10", build, machine)
    if system == "Darwin":
        return "macOS %s，%s" % (platform.mac_ver()[0] or platform.release(), machine)
    return "%s %s，%s" % (system, platform.release(), machine)


def _shell_line():
    shell = os.environ.get("SHELL", "") or os.environ.get("BASH", "")
    if os.name == "nt":
        lowered = shell.lower()
        if "bash" in lowered:
            return "Windows + Bash（Git Bash）。命令按 Bash 写；只有 PowerShell 才有的能力先说明再换写法"
        if not lowered:
            return ("未确认（环境里没有 SHELL）：无法断定当前是 PowerShell 还是 Git Bash，"
                    "先确认终端类型再决定写法，不要凭平台猜")
        return "Windows + %s。避免只有 Linux/macOS 才支持的写法，如 ls -la" % Path(shell).name
    return "POSIX shell（%s），命令按 sh 兼容写法" % (Path(shell).name or "sh")


def _git_line():
    raw = _run_version(["git", "--version"])
    if not raw:
        return "未检测到（git 不在 PATH）"
    parts = raw.split()
    return parts[2] if len(parts) > 2 else raw


def _node_line():
    if not shutil.which("node"):
        return "未检测到（项目若不需要可忽略）"
    node = _run_version(["node", "--version"])
    npm = _run_version(["npm", "--version"])
    return "%s（npm %s）" % (node, npm) if npm else node


ENV_BODY = """1. **操作系统**：{os}
2. **终端与命令风格**：{shell}
3. **Python**：{python}
4. **Git**：{git}
5. **Node.js**：{node}
6. **文件编码与换行**：新文件写 UTF-8 + LF；已有文件沿用原编码与换行。
7. **虚拟环境**：{venv}
8. **记忆脚本**：`{script}`

每次会话开始读一次即可；它只决定命令怎么写，不参与「该记什么」的判断。

本文件记的是这台机器，不随记忆入库：纳入版本库时它被单独忽略。
"""


def _venv_line(root):
    for name in (".venv", "venv", "env"):
        candidate = root / name
        if candidate.is_dir() and (candidate / ("Scripts" if os.name == "nt" else "bin")).is_dir():
            return "项目内有 `%s`，执行 Python 相关命令优先用它" % name
    return "未发现项目内虚拟环境；安装依赖默认建在项目内，除非用户明确要求全局"


def render_env(root):
    stamp = date.today().isoformat()
    head = (
        "# 环境\n\n"
        "由 `memory.py init` 于 %s 探测生成。环境变化后重跑 `memory.py init --refresh-env` 更新。\n\n"
        % stamp
    )
    return head + ENV_BODY.format(
        os=_os_line(),
        shell=_shell_line(),
        python="%s（%s）" % (platform.python_version(), sys.executable),
        git=_git_line(),
        node=_node_line(),
        venv=_venv_line(root),
        script=(SKILL_ROOT / "scripts" / "memory.py").as_posix(),
    )



def _has_section(text, keyword="项目记忆"):
    """只有标题恰好是认可形式之一，才算已注入入口。"""
    in_fence = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not re.match(r"^##(?!#)\s+", stripped):
            continue
        if re.sub(r"\s+", " ", stripped) in ENTRY_TITLES:
            return True
    return False


def _preflight(root):
    targets = [root / name for name in ENTRY_FILES] + [root / ".gitignore"]
    for path in targets:
        if path.exists() and detect_encoding(path) is None:
            raise SystemExit(
                "无法安全解码 %s（不是 UTF-8 或 UTF-16），未做任何修改。请先转码再运行。" % path
            )


def cmd_init(args):
    root = resolve_root(args)
    _preflight(root)
    _warn_root_mismatch(root, strict=False, explicit=bool(getattr(args, "root", None)))
    base = mem_dir(root)
    dry = bool(getattr(args, "dry_run", False))
    rebuild = bool(getattr(args, "rebuild_index", False))

    # 记忆目录还在、索引却没了：多半是被误删或写坏。这时写空模板会把
    # 只存在于索引里的一句话决策全部抹掉，所以默认拒绝。
    if base.is_dir() and not (base / "MEMORY.md").exists() and not rebuild:
        raise SystemExit(
            "拒绝初始化：%s 已存在，但 MEMORY.md 不见了。写成空模板会让只存在索引里的事实彻底消失。\n"
            "先这么查：看 topic/ 与 journal/ 里还剩什么；确认索引确实需要重建，再加 --rebuild-index。"
            % base
        )

    if dry:
        out("仅预览，不写任何文件：")

    def mkdirs(path):
        if not dry:
            path.mkdir(parents=True, exist_ok=True)

    for name in ("", "topic", "journal"):
        mkdirs(base / name)

    created = []
    index = base / "MEMORY.md"
    if index.exists():
        out("保留已有：%s" % index)
    else:
        template = ASSETS / "_template" / "MEMORY.md"
        if not dry:
            write_text(index, read_text(template) if template.exists() else "# 项目记忆\n")
        created.append(str(index))
        if dry:
            out("将创建：%s" % index)

    for sub in ("topic", "journal"):
        keep = base / sub / ".gitkeep"
        if not (base / sub).is_dir() or not any((base / sub).iterdir()):
            if not dry:
                write_text(keep, "")
            created.append(str(keep))
            if dry:
                out("将创建：%s" % keep)

    env = base / "ENV.md"
    if env.exists() and not getattr(args, "refresh_env", False):
        out("保留已有环境记录：%s" % env)
    else:
        existed = env.exists()
        if not dry:
            write_text(env, render_env(root))
        created.append(str(env))
        out("%s环境记录：%s" % ("将刷新" if dry and existed else ("将写入" if dry else ("已刷新" if existed else "已写入")), env))

    _set_ignored(root, args.git is not True, dry=dry)

    if getattr(args, "no_entries", False):
        out("按要求跳过入口文档；记忆不会被自动加载，需要手工在入口文档里引用")
    else:
        for name, action in _install_entries(root, dry=dry):
            out("入口 %-28s %s" % (name, action))

    if dry:
        out("预览结束：没有写入任何文件。确认无误后去掉 --dry-run 再运行一次。")
        return 0

    missing = [p for p in (index, base / "topic", base / "journal") if not p.exists()]
    if missing:
        raise SystemExit("初始化不完整，缺少：%s" % ", ".join(map(str, missing)))

    out("记忆目录：%s" % base)
    out("新建：%d 项" % len(created))
    return 0


def _prepend(text, block):
    """把 block 放到文档顶部；首行是一级标题时放到标题之后，避免破坏文档结构。

    先归一成 LF 再拼，最后按原文件的换行写回——直接在 CRLF 文本上切片会留下孤立的 \\r。
    """
    nl = detect_newline(text)
    block_text = block.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    doc = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    match = re.match(r"^#[^\n]*\n*", doc)
    if match and doc.startswith("# "):
        head = doc[: match.end()].rstrip("\n")
        rest = doc[match.end():].lstrip("\n")
        merged = head + "\n\n" + block_text + "\n" + ("\n" + rest if rest else "")
    else:
        rest = doc.lstrip("\n")
        merged = block_text + "\n\n" + rest if rest else block_text + "\n"
    return merged.rstrip("\n").replace("\n", nl) + nl


def _ensure_full(path, snippet, dry=False):
    if path.exists():
        encoding = detect_encoding(path)
        if encoding is None:
            return "跳过（编码无法识别）"
        text = read_text(path)
        if _has_section(text):
            return "已含入口章节"
        if not dry:
            write_text(path, _prepend(text, snippet), encoding=encoding)
        return "将在顶部插入" if dry else "已在顶部插入"
    if not dry:
        write_text(path, snippet.rstrip() + "\n")
    return "将创建" if dry else "已创建"


def _ensure_reference(path, dry=False):
    if path.exists():
        encoding = detect_encoding(path)
        if encoding is None:
            return "跳过（编码无法识别）"
        text = read_text(path)
        if re.search(r"^\s*@AGENTS\.md\s*$", text, re.M) or _has_section(text):
            return "已指向 AGENTS.md"
        if not dry:
            write_text(path, _prepend(text, REFERENCE_LINE), encoding=encoding)
        return "将在顶部插入引用" if dry else "已在顶部插入引用"
    if not dry:
        write_text(
            path,
            REFERENCE_LINE
            + "\n\n<!-- 由 super-memory 初始化生成：规则见 AGENTS.md 的「## 项目记忆」章节。 -->\n",
        )
    return "将创建" if dry else "已创建"


def _install_entries(root, dry=False):
    """AGENTS.md 写全文，其余入口文件指向 AGENTS.md。已存在的同类文件一并处理。"""
    snippet_path = ASSETS / "AGENTS.snippet.md"
    snippet = read_text(snippet_path) if snippet_path.exists() else ""
    results = []

    if not snippet:
        return [("全部入口", "跳过（assets/AGENTS.snippet.md 缺失）")]

    results.append(("AGENTS.md", _ensure_full(root / "AGENTS.md", snippet, dry)))

    for name in ("CLAUDE.md", "GEMINI.md"):
        results.append((name, _ensure_reference(root / name, dry)))

    for name in (".cursorrules", ".github/copilot-instructions.md"):
        path = root / name
        if path.exists():
            results.append((name, _ensure_full(path, snippet, dry)))
    return results


IGNORE_FORMS = {".super-memory", ".super-memory/", "/.super-memory", "/.super-memory/"}
ENV_IGNORE_FORMS = {".super-memory/ENV.md", "/.super-memory/ENV.md"}


def _set_ignored(root, ignore, dry=False):
    """ignore=True（默认）：整个记忆目录不进版本库。
    ignore=False（--git）：记忆入库，但 ENV.md 记的是这台机器，单独忽略。"""
    ignore_file = root / ".gitignore"
    if ignore_file.exists():
        encoding = detect_encoding(ignore_file)
        if encoding is None:
            raise SystemExit("无法安全解码 .gitignore，未做任何修改。")
        text = read_text(ignore_file)
        nl = detect_newline(text)
        lines = text.splitlines()
    else:
        encoding, nl, lines = "utf-8", "\n", []

    forms = IGNORE_FORMS | ENV_IGNORE_FORMS
    if any(item.strip().startswith("!") and MEMORY_DIR in item for item in lines):
        out("检测到 %s 的否定规则，按已纳入版本库处理，未改动 .gitignore" % MEMORY_DIR)
        return

    dir_present = any(item.strip() in IGNORE_FORMS for item in lines)
    env_present = any(item.strip() in ENV_IGNORE_FORMS for item in lines)
    want_dir = bool(ignore)
    want_env = not ignore
    if dir_present == want_dir and env_present == want_env:
        out("忽略规则已符合预期：%s" % ("整个记忆目录不进版本库" if ignore else "记忆入库，仅排除 ENV.md"))
        return

    kept = [item for item in lines if item.strip() not in forms]
    if want_dir:
        kept.append(MEMORY_DIR + "/")
    if want_env:
        kept.append(MEMORY_DIR + "/ENV.md")
    content = nl.join(kept).rstrip()
    if not dry:
        write_text(ignore_file, content + nl if content else "", encoding=encoding)
    out("%s忽略规则：%s" % ("将更新" if dry else "已更新",
                        "整个记忆目录不进版本库" if ignore else "记忆入库，仅排除 ENV.md"))


def _arg_or_stdin(value):
    """参数写成 - 时从标准输入读：中文引号、括号、感叹号在命令行里容易转义出错。"""
    if value != "-":
        return value
    return sys.stdin.read()


def cmd_add(args):
    root = resolve_root(args)
    _warn_root_mismatch(root)
    base = mem_dir(root)
    if not base.exists():
        raise SystemExit("还没有记忆目录，先运行 init。")

    stamp = date.today().isoformat()
    if args.fact:
        fact = _arg_or_stdin(args.fact).strip()
        if not fact:
            raise SystemExit("--fact 不能为空。")
        if "\n" in fact or "\r" in fact:
            raise SystemExit("--fact 只能一行；多段内容请写进 topic/<主题>.md。")
        index = base / "MEMORY.md"
        if not index.exists():
            raise SystemExit("索引不存在：先从 journal/ 与 topic/ 反推；确实要重建空索引再跑 init --rebuild-index。")
        hint = SECRET_HINTS.search(fact)
        if hint and not getattr(args, "force", False):
            raise SystemExit(
                "未写入：这条看起来含密钥或私钥（命中 %r）。凭据不进记忆，--git 模式下还会进共享仓库；"
                "确属误判时加 --force。" % (hint.group(1) or hint.group(2))
            )
        if hint:
            out("提示：按 --force 写入疑似凭据 %r；请确认它不是真实密钥。"
                % (hint.group(1) or hint.group(2)))
        text = "- %s %s" % (stamp, fact)
        if len(text) > INDEX_MAX_CHARS and not getattr(args, "force", False):
            raise SystemExit(
                "未写入：这一行 %d 字符，超过 %d。索引只放一句话，请把正文写进 "
                "topic/<主题>.md 并在索引留一行指针；确实要放索引时加 --force。"
                % (len(text), INDEX_MAX_CHARS)
            )
        if len(text) > INDEX_MAX_CHARS:
            out("提示：这一行 %d 字符，超过 %d；check 会报这一条。" % (len(text), INDEX_MAX_CHARS))
        body = read_text(index)
        duplicate = [line for line in body.splitlines() if entry_content(line) == fact]
        if duplicate:
            out("已存在相同事实（日期可能不同）：%s" % duplicate[0].strip())
            out("要改判用 replace --old \"<旧内容里的几个字>\" --new \"<新结论>\"。")
            return 0
        lines = body.splitlines()
        head, rest = [], list(lines)
        while rest and not INDEX_ENTRY.match(rest[0]):
            head.append(rest.pop(0))
        write_like(index, "\n".join(head + [text] + rest).rstrip() + "\n")
        if text not in read_text(index):
            raise SystemExit("写入后校验未通过，可能与其他进程冲突；请重跑本命令添加这一条。")
        out("已写入索引：%s" % text)
        return 0

    if args.journal:
        entry = _arg_or_stdin(args.journal).strip()
        if "\n" in entry or "\r" in entry:
            raise SystemExit("--journal 只能一行；多段内容请写进 topic/<主题>.md。")
        if not entry:
            raise SystemExit("--journal 不能为空。")
        month = stamp[:7]
        day = stamp[5:]
        new_line = "- %s %s" % (day, entry)
        target = base / "journal" / ("%s.md" % month)
        if not target.exists():
            write_like(target, "# %s\n\n" % month)
        lines = read_text(target).splitlines()
        # 标题之后恰好留一个空行；条目之间不留空行。
        if len(lines) <= 1 or lines[1].strip():
            lines.insert(1, "")
        entry_re = re.compile(r"^- (\d{2}-\d{2})\s+\S")
        insert_at = len(lines)
        for number, line in enumerate(lines):
            match = entry_re.match(line)
            if match and match.group(1) <= day:
                insert_at = number
                break
        lines.insert(insert_at, new_line)
        write_like(target, "\n".join(lines) + "\n")
        out("已追加流水：%s" % target)
        return 0

    raise SystemExit("需要 --fact 或 --journal 之一。")


def _index_lines(base):
    index = base / "MEMORY.md"
    if not index.exists():
        raise SystemExit("索引不存在：先从 journal/ 与 topic/ 反推；确实要重建空索引再跑 init --rebuild-index。")
    return index, read_text(index).splitlines()


def _match_entries(lines, needle):
    return [number for number, line in enumerate(lines)
            if (content := entry_content(line)) is not None and needle in content]


def _count_entries(text):
    return sum(1 for line in text.splitlines() if entry_content(line) is not None)


def cmd_forget(args):
    root = resolve_root(args)
    _warn_root_mismatch(root)
    index, lines = _index_lines(mem_dir(root))
    needle = args.fact.strip()
    if not needle:
        raise SystemExit("--fact 不能为空；给出要删掉的那条里的几个字。")
    hits = _match_entries(lines, needle)
    if not hits:
        out("索引里没有匹配 %r 的条目，未做修改。" % needle)
        out("要删的是 topic/ 或 journal/ 里的内容时，直接改对应文件。")
        return 1
    if len(hits) > 1 and not args.all:
        out("匹配到 %d 条，未做修改；用更具体的词，或加 --all 全部删除：" % len(hits))
        for number in hits:
            out("  " + lines[number].strip())
        return 1

    removed = [lines[number].strip() for number in hits]
    for number in reversed(hits):
        del lines[number]
    write_like(index, "\n".join(lines).rstrip() + "\n")
    after = read_text(index)
    for item in removed:
        if item in after:
            raise SystemExit("删除未生效：%s；请重跑同一条命令。" % item)
        out("已删除：%s" % item)
    out("索引剩 %d 条。" % _count_entries(after))
    return 0


def cmd_replace(args):
    root = resolve_root(args)
    _warn_root_mismatch(root)
    index, lines = _index_lines(mem_dir(root))
    needle = args.old.strip()
    new = args.new.strip()
    if not needle or not new:
        raise SystemExit("--old 与 --new 都不能为空。")
    if "\n" in new or "\r" in new:
        raise SystemExit("--new 只能一行；多段内容请写进 topic/<主题>.md。")
    new_len = len("- %s %s" % (date.today().isoformat(), new))
    if new_len > INDEX_MAX_CHARS and not getattr(args, "force", False):
        raise SystemExit(
            "未写入：新结论 %d 字符，超过 %d。索引只放一句话，正文请写进 "
            "topic/<主题>.md；确实要放索引时加 --force。" % (new_len, INDEX_MAX_CHARS)
        )
    hits = _match_entries(lines, needle)
    if not hits:
        out("索引里没有匹配 %r 的条目，未做修改。" % needle)
        return 1
    if len(hits) > 1 and not args.all:
        out("匹配到 %d 条，未做修改；用更具体的词，或加 --all 全部替换：" % len(hits))
        for number in hits:
            out("  " + lines[number].strip())
        return 1

    out("即将覆盖：")
    for number in hits:
        out("  " + lines[number].strip())
    out("旧行里的理由（当初为什么否决另一条路）先移进 topic/ 的「## 历史」，否则替换后就没了。")

    stamp = date.today().isoformat()
    for number in hits:
        match = ENTRY_DATE.match(lines[number])
        keep = match.group(2) if args.keep_date else stamp
        lines[number] = "%s- %s %s" % (match.group(1), keep, new)
    write_like(index, "\n".join(lines).rstrip() + "\n")

    after = read_text(index)
    contents = [entry_content(line) for line in after.splitlines()]
    if contents.count(new) < len(hits):
        raise SystemExit("替换后校验未通过；请重跑同一条命令，或手工核对索引。")
    out("已更新 %d 条为：%s" % (len(hits), new))
    if not args.keep_date:
        out("日期已记为今天（改判日期）。")
    return 0


def cmd_search(args):
    root = resolve_root(args)
    _warn_root_mismatch(root)
    base = mem_dir(root)
    if not base.exists():
        raise SystemExit("还没有记忆目录，先运行 init。")
    if not (base / "MEMORY.md").exists():
        raise SystemExit(
            "索引 MEMORY.md 不存在：记忆可能被误删或写坏。先从 journal/ 与 topic/ 反推；"
            "确实要重建空索引再跑 init --rebuild-index。"
        )
    try:
        read_text(base / "MEMORY.md")
    except (OSError, DecodeError):
        raise SystemExit(
            "索引 MEMORY.md 不是 UTF-8/UTF-16 编码，检索会漏掉全部一句话结论；先转码再查。"
        )

    terms = [t for t in args.query.split() if t]
    if not terms:
        raise SystemExit("请给出关键词。")
    if args.topic:
        name = args.topic.strip()
        scope = base / "topic" / ("%s.md" % name)
        if not scope.exists() and (base / "topic").is_dir():
            folded = name.casefold()
            for candidate in sorted((base / "topic").glob("*.md")):
                if candidate.stem.casefold() == folded:
                    scope = candidate
                    break
        if not scope.resolve().is_relative_to(base.resolve()):
            raise SystemExit("检索范围必须在记忆目录内。")
    else:
        scope = base
    if not scope.exists():
        raise SystemExit("检索范围不存在：%s" % scope)

    paths = [scope] if scope.is_file() else sorted(scope.rglob("*.md"))
    hits = []
    skipped = []
    for path in paths:
        relative_parts = path.relative_to(base).parts if path.is_relative_to(base) else path.parts
        if any(part in SKIP_DIRS for part in relative_parts):
            continue
        try:
            lines = read_text(path).splitlines()
        except (OSError, DecodeError):
            skipped.append(path.relative_to(base).as_posix() if path.is_relative_to(base) else str(path))
            continue
        for number, line in enumerate(lines, 1):
            score = sum(1 for term in terms if term in line)
            if score:
                hits.append((score, path.relative_to(base).as_posix(), number, line.strip()))

    if skipped:
        out("跳过 %d 个无法按 UTF-8/UTF-16 解码的文件（转成 UTF-8 后重新检索）：%s"
            % (len(skipped), "、".join(skipped[:5]) + ("…" if len(skipped) > 5 else "")))

    if not hits:
        out("未找到包含 %s 的记录。" % " / ".join(terms))
        out("建议：查提交记录、询问用户，或从当前代码反推；不要凭印象补理由。")
        return 0

    hits.sort(key=lambda item: (-item[0], item[1], item[2]))
    shown = hits[: args.limit]
    for _, rel, number, line in shown:
        out("%s:%d: %s" % (rel, number, line))
    if len(hits) > len(shown):
        out("共 %d 条命中，只显示前 %d 条；用 --limit 调整。" % (len(hits), len(shown)))
    return 0


def _index_text(index):
    """读索引正文用于结构比对；读不到时返回空串，由调用方决定是否告警。"""
    if not index.exists():
        return ""
    try:
        return read_normalized(index)
    except (OSError, DecodeError):
        return ""


def _check_index(base, problems, max_lines):
    """索引本身的条数、行格式与单行长度。"""
    index = base / "MEMORY.md"
    if not index.exists():
        problems.append("缺少 MEMORY.md")
        return
    try:
        body = read_normalized(index)
    except (OSError, DecodeError):
        problems.append("索引 MEMORY.md 不是 UTF-8/UTF-16 编码，读不了；转码后再运行")
        body = ""
    count = sum(1 for line in body.splitlines() if INDEX_ENTRY.match(line))
    if count > max_lines:
        problems.append("索引 %d 条，超过 %d 条，建议收进 topic/" % (count, max_lines))
    if count == 0:
        in_comment, stray = False, False
        for line in body.splitlines():
            stripped = line.strip()
            if in_comment:
                in_comment = "-->" not in stripped
                continue
            if stripped.startswith("<!--"):
                in_comment = "-->" not in stripped
                continue
            if stripped and not stripped.startswith("#"):
                stray = True
                break
        if stray:
            problems.append("索引没有任何符合「- 日期 内容」的条目，内容无法检索")
    in_comment = False
    for line in body.splitlines():
        stripped = line.strip()
        if in_comment:
            in_comment = "-->" not in stripped
            continue
        if stripped.startswith("<!--"):
            in_comment = "-->" not in stripped
            continue
        if not INDEX_ENTRY.match(line):
            if stripped.startswith("-"):
                problems.append("索引有一行不符合「- 日期 内容」格式：%s" % stripped[:40])
                break
            continue
        if len(stripped) > INDEX_MAX_CHARS:
            problems.append("索引有一行 %d 字符，超过 %d；建议改用 topic/" % (len(stripped), INDEX_MAX_CHARS))
            break


def _check_library(base, index, problems):
    """全库 Markdown 的模板占位符与多结论行。"""
    for path in base.rglob("*.md"):
        if path == index:
            continue
        try:
            text = read_normalized(path)
        except (OSError, DecodeError):
            # topic/ 下由 _check_topics 统一报告，避免同一个文件报两次
            if path.parent.name != "topic":
                problems.append("%s 不是 UTF-8/UTF-16 编码，读不了；转码后再检查"
                                % path.relative_to(base).as_posix())
            continue
        if re.search(r"^结论：\{.*\}", text, re.M) or re.search(r"^\{[^}]*\}$", text, re.M):
            problems.append("%s 残留模板占位符" % path.relative_to(base).as_posix())
        if len(CONCLUSION.findall(text)) > 1:
            problems.append("%s 有多条「结论：」，只应保留一条" % path.relative_to(base).as_posix())


def _check_topics(base, index_text, problems):
    """索引指针是否悬空，以及每个主题文件的命名与结论行。"""
    for name in sorted(set(TOPIC_MENTION.findall(index_text))):
        if not (base / "topic" / ("%s.md" % name)).exists():
            problems.append("索引提到的 topic/%s.md 不存在" % name)

    topic_dir = base / "topic"
    if not topic_dir.is_dir():
        return
    for path in sorted(topic_dir.glob("*.md")):
        try:
            text = read_normalized(path)
        except (OSError, DecodeError):
            problems.append("topic/%s.md 不是 UTF-8/UTF-16 编码，读不了；转码后再检查" % path.stem)
            continue
        if not re.search(r"topic/%s\.md" % re.escape(path.stem), index_text):
            problems.append("topic/%s.md 没有被索引引用" % path.stem)
        if not text.lstrip().startswith("# "):
            problems.append("topic/%s.md 缺少一级标题；首行必须是 `# <主题>`，结论行写在它下面" % path.stem)
        if not TOPIC_NAME.fullmatch(path.stem):
            problems.append("topic/%s 文件名不符合「字母、数字、下划线、连字符，最长 64」" % path.stem)
            continue
        match = CONCLUSION.search(text)
        if not match:
            problems.append(
                "topic/%s.md 缺少结论行：正文第一行应为「结论：<一句话>。最后确认 YYYY-MM-DD。」，"
                "用全角句号、日期用短横线" % path.stem)
            continue
        ahead = [line for line in text[: match.start()].splitlines()
                 if line.strip() and not re.match(r"^#\s", line)]
        if ahead:
            problems.append("topic/%s.md 的「结论：」应在正文最前面，现在它前面还有内容" % path.stem)


def _check_entries(root, base, problems):
    """ENV.md 与入口文档：存在、可解码、指向记忆。"""
    if not (base / "ENV.md").exists():
        problems.append("缺少 ENV.md，会话开始没有系统与版本依据；重跑 init --refresh-env 生成")

    agents = root / "AGENTS.md"
    if not agents.exists():
        problems.append("项目根缺少 AGENTS.md，会话不会自动加载记忆")
    else:
        try:
            text = read_text(agents)
        except (OSError, DecodeError):
            text = None
            problems.append("AGENTS.md 不是 UTF-8/UTF-16 编码，读不了；转码后再检查")
        if text is not None:
            lines = len(text.splitlines())
            if lines > 200:
                problems.append(
                    "AGENTS.md 有 %d 行，入口规则容易被淹没；用户没要求整理时，不要为此改动它" % lines)
            if not _has_section(text):
                problems.append("AGENTS.md 缺少「项目记忆」二级标题（代码块内的不算）")
            else:
                refs = [item for item in re.findall(r"`([^`]+)`", text) if MEMORY_DIR in item]
                if not refs:
                    problems.append("AGENTS.md 里没有指向 %s 的反引号路径" % MEMORY_DIR)
                for ref in refs:
                    if not (root / ref).exists():
                        problems.append("AGENTS.md 提到的 %s 不存在" % ref)

    for name in ("CLAUDE.md", "GEMINI.md"):
        path = root / name
        if not path.exists():
            continue
        try:
            text = read_text(path)
        except (OSError, DecodeError):
            problems.append("%s 不是 UTF-8/UTF-16 编码，读不了；转码后再检查" % name)
            continue
        if not re.search(r"@AGENTS\.md", text) and not _has_section(text):
            problems.append("%s 既没有引用 AGENTS.md，也没有入口章节" % name)


def cmd_check(args):
    root = resolve_root(args)
    _warn_root_mismatch(root)
    base = mem_dir(root)
    if not base.exists():
        raise SystemExit("还没有记忆目录，先运行 init。")

    index = base / "MEMORY.md"
    problems = []
    _check_index(base, problems, args.max_index_lines)
    _check_library(base, index, problems)
    _check_topics(base, _index_text(index), problems)
    _check_entries(root, base, problems)

    if problems:
        for item in problems:
            out("WARN %s" % item)
        return 1
    out("OK 索引、占位符、指针、入口均正常")
    return 0


def build_parser():
    base = argparse.ArgumentParser(add_help=False)
    base.add_argument("--root", help="项目根；默认从当前目录向上查找 .git")

    parser = argparse.ArgumentParser(prog="memory.py", description="维护项目根 .super-memory/")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", parents=[base], help="初始化记忆目录并注入入口")
    group = p_init.add_mutually_exclusive_group()
    group.add_argument("--git", dest="git", action="store_true", help="纳入版本库，不写忽略")
    group.add_argument("--no-git", dest="git", action="store_false", help="写入忽略（默认）")
    p_init.add_argument("--refresh-env", dest="refresh_env", action="store_true",
                        help="重新探测环境并覆盖 ENV.md")
    p_init.add_argument("--no-entries", dest="no_entries", action="store_true",
                        help="只建记忆目录，不改动任何入口文档")
    p_init.add_argument("--dry-run", dest="dry_run", action="store_true",
                        help="只预览会改动哪些文件，不写盘")
    p_init.add_argument("--rebuild-index", dest="rebuild_index", action="store_true",
                        help="MEMORY.md 丢失时确认重建空索引（会丢掉只存在于索引里的条目）")
    p_init.set_defaults(git=None, refresh_env=False, no_entries=False, dry_run=False,
                        rebuild_index=False, func=cmd_init)

    p_add = sub.add_parser("add", parents=[base], help="追加一条记忆")
    exclusive = p_add.add_mutually_exclusive_group(required=True)
    exclusive.add_argument("--fact", help="一行事实，插入索引顶部；写成 - 从标准输入读")
    exclusive.add_argument("--journal", help="当日流水，追加到当月文件；写成 - 从标准输入读")
    p_add.add_argument("--force", action="store_true", help="超过 120 字符仍写进索引")
    p_add.set_defaults(func=cmd_add, force=False)

    p_forget = sub.add_parser("forget", parents=[base], help="删除索引里的一条记忆")
    p_forget.add_argument("--fact", required=True, help="要删除那条里的几个字")
    p_forget.add_argument("--all", action="store_true", help="命中多条时全部删除")
    p_forget.set_defaults(func=cmd_forget)

    p_replace = sub.add_parser("replace", parents=[base], help="改判索引里的一条记忆")
    p_replace.add_argument("--old", required=True, help="旧条目里的几个字")
    p_replace.add_argument("--new", required=True, help="新的一句话结论")
    p_replace.add_argument("--keep-date", dest="keep_date", action="store_true",
                           help="保留原日期，只改文字")
    p_replace.add_argument("--all", action="store_true", help="命中多条时全部替换")
    p_replace.add_argument("--force", action="store_true", help="超过 120 字符仍写进索引")
    p_replace.set_defaults(func=cmd_replace, keep_date=False, force=False)

    p_search = sub.add_parser("search", parents=[base], help="按关键词检索")
    p_search.add_argument("--query", required=True, help="两三个区分度高的词，空格分隔")
    p_search.add_argument("--topic", help="只搜某个主题")
    p_search.add_argument("--limit", type=int, default=20, help="最多输出条数")
    p_search.set_defaults(func=cmd_search)

    p_check = sub.add_parser("check", parents=[base], help="检查索引与指针")
    p_check.add_argument("--max-index-lines", type=int, default=80)
    p_check.set_defaults(func=cmd_check)

    return parser


def main(argv=None):
    if sys.version_info < (3, 10):
        out("需要 Python 3.10 或更高版本；当前是 %s。请换解释器后重试。" % platform.python_version())
        return 2
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except DecodeError as exc:
        out("无法安全解码：%s" % exc)
        if args.command == "init":
            out("该文件不是 UTF-8 或 UTF-16；初始化没有改动任何文件。请先转码再运行。")
        else:
            out("该文件不是 UTF-8 或 UTF-16；这次操作没有写入。转码后再运行。")
        return 2
    except OSError as exc:
        out("操作失败：%s" % exc)
        if args.command == "init":
            out("已写入的部分保留；处理权限或占用后重跑 init 即可收敛。")
        else:
            out("这一条没有写进去；处理占用后重跑同一条命令。")
        return 2


if __name__ == "__main__":
    sys.exit(main())
