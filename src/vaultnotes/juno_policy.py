"""What a Juno chat may do without a pop-up.

Juno chats (Slack requests from juno-watch, the chats that carry a hidden
``context``) run with nobody watching.  Juan's rule, 2026-12-07: don't ask him
about reads, tools or Slack posts.  Ask only before a destructive change or
anything that could do harm without supervision.

:func:`auto_allow` returns True when the request is on the safe side.  False
never refuses anything: the pop-up shows as before.  Unknown means False, so a
new program or tool asks until it's added here.  Everything else stays in
force: the Encrypted-vault refusal and deny rules, the post-audit gate and the
PHI hooks.  Those run outside this module.

Safe:  reading, searching, the agents, ToolSearch, Slack reads and posts
       (the post gate still needs a passing post-auditor), Jira/Confluence
       reads, read-only shell commands, Juan's query tools (notes.py, logq,
       sqlq, semsearch...), and writes inside the scratch folders.
Asks:  edits to repos, tools, ~/.claude (memory, agents, hooks, settings),
       deleting files, git commits/pushes/resets, Jira/Confluence writes,
       new Slack channels/canvases/lists/uploads, web fetches, curl, inline
       code that runs other programs or writes outside scratch, and anything
       unknown.
"""
from __future__ import annotations

import ast
import collections
import posixpath
import re
from pathlib import Path
from typing import Any, Callable, Iterable

# -- tools -----------------------------------------------------------------
SAFE_TOOLS = frozenset({
    "Read", "Glob", "Grep", "LS", "NotebookRead", "TodoWrite", "Task", "Agent", "Skill",
    "ToolSearch", "SendMessage", "ListAgents", "Monitor", "TaskOutput", "BashOutput",
    "TaskStop", "KillShell", "KillBash", "CronList",
})
EDIT_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
SLACK = "mcp__plugin_slack_slack__"
SLACK_SAFE = frozenset({
    "slack_read_channel", "slack_read_thread", "slack_read_user_profile", "slack_read_canvas",
    "slack_read_file", "slack_read_list", "slack_read_list_comments", "slack_get_reactions",
    "slack_list_channel_members", "slack_list_user_channels", "slack_search_channels",
    "slack_search_emojis", "slack_search_public", "slack_search_public_and_private",
    "slack_search_users", "slack_send_message", "slack_send_message_draft",
    "slack_schedule_message", "slack_add_reaction",
})
ATLASSIAN = "mcp__atlassian__"
ATLASSIAN_SAFE = frozenset({
    "atlassianUserInfo", "discover", "executeRead", "getAccessibleAtlassianResources",
    "getConfluenceContent", "getGraphContext", "getGraphObject", "getJiraIssue",
    "getLoomObjectsContent", "getPeopleInfo", "getWorkActivity", "getWorkPortfolio",
    "getCollaborators", "listJiraIssueComments", "search", "searchConfluence",
    "searchJiraIssuesUsingJql",
})
AZURE = "mcp__azure__"
AZURE_SAFE = frozenset({
    "monitor", "applicationinsights", "resourcehealth", "group_list", "group_resource_list",
    "subscription_list", "documentation", "get_azure_bestpractices", "advisor", "pricing",
})
#: Files whose contents are secrets: a read of one asks.
SECRET_RE = re.compile(r"(\.vnkey|client_secret|mcp-token|\.pem|\.pfx|\.p12|id_rsa|id_ed25519|"
                       r"/\.ssh/|/\.aws/|/\.azure/|/\.kube/|\.env$)", re.I)

# -- paths -----------------------------------------------------------------
PROTECTED_SEGMENTS = frozenset({".claude", ".git", ".ssh", ".gnupg", ".aws", ".azure", ".kube"})


def _norm(path: str, cwd: str | None, home: str) -> str | None:
    """``path`` as a clean ``C:/...`` posix string, or None when it can't be pinned down."""
    if not isinstance(path, str) or not path.strip() or any(c in path for c in "$`*?\n\r"):
        return None
    p = path.strip().replace("\\", "/")
    if p.startswith("~/") or p == "~":
        p = home + p[1:]
    m = re.match(r"^/([a-zA-Z])(/|$)", p)
    if m and not p.startswith(("/tmp", "/dev/")):
        p = f"{m.group(1).upper()}:/{p[3:]}"
    if p.startswith("/tmp"):
        p = home + "/AppData/Local/Temp" + p[4:]
    if not re.match(r"^[A-Za-z]:/", p) and not p.startswith("/dev/"):
        if cwd is None:
            return None
        p = cwd.rstrip("/") + "/" + p
    p = posixpath.normpath(p)
    return p


def _inside(child: str, parent: str) -> bool:
    child, parent = child.casefold().rstrip("/"), parent.casefold().rstrip("/")
    return child == parent or child.startswith(parent + "/")


class _Paths:
    def __init__(self, home: Path | str | None):
        self.home = Path(home or Path.home()).as_posix().rstrip("/")
        h = self.home
        self.scratch = [f"{h}/scratch", f"{h}/tools/sqlq/scratch", f"{h}/tools/logq/scratch",
                        f"{h}/tools/scratch", f"{h}/AppData/Local/Temp"]
        self.tools = f"{h}/tools"
        self.notes_py = f"{h}/repos/vaultnotes/notes.py"

    def norm(self, path: str, cwd: str | None) -> str | None:
        return _norm(path, cwd, self.home)

    def is_scratch(self, path: str | None) -> bool:
        if path is None:
            return False
        if path.casefold() in ("/dev/null", "nul", "/dev/stdout", "/dev/stderr"):
            return True
        parts = path.casefold().split("/")
        if any(seg in parts for seg in PROTECTED_SEGMENTS):
            return False
        return any(_inside(path, root) for root in self.scratch)

    def is_tool_script(self, path: str | None) -> bool:
        """One of Juan's tools (query/search/read tools), not a deploy or task-registration script."""
        if path is None:
            return False
        if path.casefold() == self.notes_py.casefold():
            return True
        if not _inside(path, self.tools):
            return False
        lower = path.casefold()
        if "/vaultnotes-deploy/" in lower or "/node22/" in lower or "/flm-" in lower:
            return False
        name = lower.rsplit("/", 1)[-1]
        return not re.search(r"deploy|register|schedule|install|uninstall|setup", name)


# -- inline python -----------------------------------------------------------
PY_SAFE_MODULES = frozenset({
    "json", "re", "sys", "os", "collections", "datetime", "math", "statistics", "itertools",
    "functools", "csv", "glob", "pathlib", "string", "textwrap", "time", "decimal", "fractions",
    "hashlib", "base64", "operator", "pprint", "heapq", "bisect", "calendar", "zoneinfo",
    "unicodedata", "difflib", "html", "typing", "dataclasses", "enum", "uuid", "random",
    "struct", "binascii", "io", "fnmatch", "urllib",
})
PY_BAD_NAMES = frozenset({
    "exec", "eval", "compile", "__import__", "getattr", "setattr", "delattr", "globals", "locals",
    "vars", "breakpoint", "input", "memoryview",
})
#: ``write``/``writelines`` are fine: the only writable handle these modules hand out is
#: ``open(path, "w")``, and that is checked (scratch only, 2026-12-07).
PY_BAD_ATTRS = frozenset({
    "unlink", "rmdir", "removedirs", "rmtree", "rename", "renames", "write_text", "FileIO",
    "write_bytes", "mkdir", "makedirs", "symlink", "symlink_to", "hardlink_to", "link",
    "chmod", "chown", "lchmod", "truncate", "kill", "killpg", "system", "popen", "startfile",
    "putenv", "unsetenv", "touch", "copy", "copyfile", "copytree", "copy2", "move", "urlopen",
    "urlretrieve", "request", "connect", "send", "sendall", "execv", "execve", "execl", "execlp",
    "execvp", "spawnl", "spawnv", "fork", "remove", "replace", "chdir", "utime",
})
#: Attributes of these names are never called (os.remove, shutil.anything...).
PY_MODULE_OBJECTS = frozenset({"os", "shutil", "subprocess", "socket", "pathlib"})
PY_COMMON_STR_METHODS = frozenset({"replace", "remove"})


def python_code_ok(code: str, scratch_ok: Callable[[str], bool] | None = None) -> bool:
    """Whether inline Python only computes and reads: safe imports, no processes, and files
    written only through ``open(<path>, "w")`` where ``scratch_ok(path)`` (a literal path, or a
    name bound once to one)."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return False
    consts = _str_consts(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.split(".")[0] not in PY_SAFE_MODULES or a.name.startswith("urllib.request")
                   for a in node.names):
                return False
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module or node.module.split(".")[0] not in PY_SAFE_MODULES \
                    or node.module.startswith("urllib.request"):
                return False
            if any(a.name in PY_BAD_ATTRS or a.name in PY_BAD_NAMES or a.name == "*" for a in node.names):
                return False
        elif isinstance(node, ast.Name) and node.id in PY_BAD_NAMES:
            return False
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                return False
            base = node.value.id if isinstance(node.value, ast.Name) else None
            if base in PY_MODULE_OBJECTS and node.attr not in ("path", "environ", "getcwd", "listdir",
                                                               "scandir", "walk", "sep", "linesep",
                                                               "Path", "PurePath", "stat", "getenv"):
                return False
            if node.attr in PY_BAD_ATTRS and not (node.attr in PY_COMMON_STR_METHODS and base not in PY_MODULE_OBJECTS
                                                  and not _is_path_like(node.value)):
                return False
        elif isinstance(node, ast.Call):
            func = node.func
            fname = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
            if fname != "open":
                continue
            plain = isinstance(func, ast.Name) or (isinstance(func.value, ast.Name) and func.value.id == "io")
            if not plain:  # Path(x).open("w"): the mode is the first argument
                if not _read_mode(node, mode_index=0):
                    return False
            elif not _read_mode(node):
                target = node.args[0] if node.args else next(
                    (k.value for k in node.keywords if k.arg == "file"), None)
                path = target.value if isinstance(target, ast.Constant) and isinstance(target.value, str) \
                    else consts.get(target.id) if isinstance(target, ast.Name) else None
                if path is None or scratch_ok is None or not scratch_ok(path):
                    return False
    return True


def _str_consts(tree: ast.AST) -> dict[str, str]:
    """Names assigned exactly once, to a plain string (``fp = r'C:/.../x.json'``)."""
    bindings: collections.Counter[str] = collections.Counter()
    for node in ast.walk(tree):  # every way a name gets (re)bound
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bindings[node.id] += 1
        elif isinstance(node, ast.arg):
            bindings[node.arg] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings[node.name] += 1
        elif isinstance(node, ast.alias):
            bindings[(node.asname or node.name).split(".")[0]] += 1
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bindings.update({n: 2 for n in node.names})
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bindings[node.name] += 1
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str) \
                and bindings[node.targets[0].id] == 1:
            out[node.targets[0].id] = node.value.value
    return out


def _is_path_like(node: ast.AST) -> bool:
    """``Path(...)``, ``p.parent``... : a ``.replace``/``.remove`` on it may touch files."""
    if isinstance(node, ast.Call):
        f = node.func
        return (isinstance(f, ast.Name) and f.id in ("Path", "PurePath")) or \
            (isinstance(f, ast.Attribute) and f.attr in ("Path", "with_suffix", "with_name"))
    return False


def _read_mode(call: ast.Call, mode_index: int = 1) -> bool:
    mode: ast.AST | None = call.args[mode_index] if len(call.args) > mode_index else None
    for kw in call.keywords:
        if kw.arg == "mode":
            mode = kw.value
    if mode is None:
        return True
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and not set(mode.value) & set("wax+")


# -- shell parsing -------------------------------------------------------------
class Unsafe(Exception):
    """The command can't be shown safe: ask."""


_OPS = ("&&", "||", ";;", "|&", ";", "|", "&", "\n", "(", ")")


def _matching(text: str, i: int, open_c: str, close_c: str) -> int:
    """Index of the bracket closing the one opened just before ``i`` (quotes respected)."""
    depth, quote = 1, None
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "\\":
            i += 2
            continue
        elif c == open_c:
            depth += 1
        elif c == close_c:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise Unsafe("unclosed bracket")


def tokenize(text: str, subs: list[str]) -> list[tuple[str, str]]:
    """Shell words and operators.  Command substitutions go to ``subs`` (checked as commands too).

    Tokens: ("w", word), ("op", op), ("r", redirect op).  ("h", heredoc body or None).
    """
    tokens: list[tuple[str, str]] = []
    word: list[str] | None = None
    heredocs: list[tuple[str, bool, bool, int]] = []
    i, n = 0, len(text)

    def flush() -> None:
        nonlocal word
        if word is not None:
            tokens.append(("w", "".join(word)))
            word = None

    def add(s: str) -> None:
        nonlocal word
        if word is None:
            word = []
        word.append(s)

    def substitution(start: int) -> int:
        """At ``$(`` (``start`` after the paren): record it, return the index after ``)``."""
        if text.startswith("(", start):  # $(( arithmetic ))
            end = _matching(text, start + 1, "(", ")")
            if end + 1 >= n or text[end + 1] != ")":
                raise Unsafe("odd arithmetic")
            return end + 2
        end = _matching(text, start, "(", ")")
        subs.append(text[start:end])
        return end + 1

    while i < n:
        c = text[i]
        if c == "\\":
            if i + 1 < n and text[i + 1] == "\n":
                i += 2
                continue
            add(text[i + 1] if i + 1 < n else "")
            i += 2
        elif c == "'":
            end = text.find("'", i + 1)
            if end < 0:
                raise Unsafe("unclosed quote")
            add(text[i + 1:end])
            i = end + 1
        elif c == '"':
            i += 1
            buf = []
            while True:
                if i >= n:
                    raise Unsafe("unclosed quote")
                ch = text[i]
                if ch == "\\" and i + 1 < n:
                    buf.append(text[i + 1] if text[i + 1] in '"\\$`\n' else "\\" + text[i + 1])
                    i += 2
                elif ch == '"':
                    i += 1
                    break
                elif ch == "$" and text.startswith("(", i + 1):
                    i = substitution(i + 2)
                    buf.append("$SUB")
                elif ch == "`":
                    end = text.find("`", i + 1)
                    if end < 0:
                        raise Unsafe("unclosed backtick")
                    subs.append(text[i + 1:end])
                    buf.append("$SUB")
                    i = end + 1
                else:
                    buf.append(ch)
                    i += 1
            add("".join(buf))
        elif c == "$" and text.startswith("(", i + 1):
            i = substitution(i + 2)
            add("$SUB")
        elif c == "$" and text.startswith("{", i + 1):
            end = _matching(text, i + 2, "{", "}")
            add(text[i:end + 1])
            i = end + 1
        elif c == "`":
            end = text.find("`", i + 1)
            if end < 0:
                raise Unsafe("unclosed backtick")
            subs.append(text[i + 1:end])
            add("$SUB")
            i = end + 1
        elif c in " \t":
            flush()
            i += 1
        elif c == "#" and word is None:
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif c == "\n":
            flush()
            tokens.append(("op", "\n"))
            i += 1
            for delim, strip, quoted, at in heredocs:
                body = []
                while i < n:
                    end = text.find("\n", i)
                    line = text[i:] if end < 0 else text[i:end]
                    i = n if end < 0 else end + 1
                    if (line.lstrip("\t") if strip else line) == delim:
                        break
                    body.append(line)
                if not quoted and any(s in "\n".join(body) for s in ("$(", "`")):
                    raise Unsafe("substitution in a heredoc")
                # the body, for `python - <<'EOF'`; None when the shell would expand $vars in it
                joined = "\n".join(body)
                tokens[at] = ("h", joined if quoted or "$" not in joined else None)
            heredocs = []
        elif c in "<>" or (c == "&" and text.startswith(">", i + 1)):
            if word is not None and "".join(word).isdigit():
                word = None  # a file descriptor: 2>
            flush()
            if text.startswith("<<<", i):
                tokens.append(("r", "<<<"))
                i += 3
            elif text.startswith("<<", i):
                i += 2
                strip = text.startswith("-", i)
                i += 1 if strip else 0
                while i < n and text[i] in " \t":
                    i += 1
                m = re.match(r"""(['"])(.*?)\1|\\?([A-Za-z0-9_]+)""", text[i:])
                if not m:
                    raise Unsafe("odd heredoc")
                quoted = bool(m.group(1)) or text[i] == "\\"
                heredocs.append((m.group(2) if m.group(1) else m.group(3), strip, quoted, len(tokens)))
                tokens.append(("h", None))
                i += m.end()
            elif text.startswith(("<(", ">("), i):
                end = _matching(text, i + 2, "(", ")")
                subs.append(text[i + 2:end])
                add("$SUB")
                i = end + 1
            else:
                m = re.match(r"&>>|&>|>>|>\||>&|<&|<>|>|<", text[i:])
                op = m.group(0)
                i += len(op)
                if op in (">&", "<&"):
                    m2 = re.match(r"\s*(\d+|-)(?=[\s;&|)]|$)", text[i:])
                    if m2:  # 2>&1: a copy of a descriptor, no file
                        i += m2.end()
                        continue
                    op = ">"
                tokens.append(("r", op))
        else:
            op = next((o for o in _OPS if text.startswith(o, i)), None)
            if op:
                flush()
                tokens.append(("op", op))
                i += len(op)
            else:
                add(c)
                i += 1
    flush()
    return tokens


def segments(tokens: list[tuple[str, str]]) -> list[tuple[list[str], list[tuple[str, str]]]]:
    """Commands: (words, [(redirect op, target)])."""
    out, words, redirs = [], [], []
    k = 0
    while k < len(tokens):
        kind, value = tokens[k]
        if kind == "op":
            if words or redirs:
                out.append((words, redirs))
            words, redirs = [], []
        elif kind == "h":
            redirs.append(("<<", value))
        elif kind == "r":
            if k + 1 < len(tokens) and tokens[k + 1][0] == "w":
                redirs.append((value, tokens[k + 1][1]))
                k += 1
            elif value != "<<<":
                raise Unsafe("redirect without a target")
        else:
            words.append(value)
        k += 1
    if words or redirs:
        out.append((words, redirs))
    return out


# -- shell rules -----------------------------------------------------------------
READ_ONLY = frozenset({
    "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "ls", "dir", "wc", "uniq", "cut", "tr",
    "echo", "printf", "pwd", "date", "diff", "cmp", "file", "stat", "du", "df", "which", "where",
    "type", "basename", "dirname", "realpath", "readlink", "test", "[", "[[", "]]", "]", "true",
    "false", ":", "jq", "column", "nl", "tac", "rev", "comm", "join", "paste", "fold", "expand",
    "seq", "sleep", "hexdump", "od", "xxd", "strings", "md5sum", "sha256sum", "sha1sum", "cksum",
    "tree", "whoami", "hostname", "uname", "printenv", "export", "unset", "local", "read", "shift",
    "exit", "return", "set", "wait", "ps", "tasklist", "ping", "nslookup", "ipconfig", "getmac",
    "base64", "iconv", "numfmt", "fmt", "sha512sum", "let", "declare", "typeset", "continue", "break",
})
KEYWORDS = frozenset({"!", "then", "do", "else", "elif", "if", "while", "until", "time", "{"})
ENDERS = frozenset({"done", "fi", "esac", "}", "do", "then", "else"})
GIT_READ = frozenset({
    "status", "log", "show", "diff", "blame", "grep", "ls-files", "ls-tree", "ls-remote", "rev-parse",
    "rev-list", "merge-base", "fetch", "describe", "shortlog", "cat-file", "for-each-ref", "name-rev",
    "show-ref", "count-objects", "whatchanged", "cherry", "version", "help", "range-diff", "annotate",
    "var", "show-branch", "diff-tree", "diff-files", "diff-index", "check-ignore", "verify-commit",
})
GIT_BRANCH_LIST = frozenset({"-a", "-r", "--all", "--remotes", "--list", "-l", "--contains",
                             "--no-contains", "--merged", "--no-merged", "--points-at",
                             "--show-current", "-v", "-vv", "--verbose"})
GIT_BRANCH_BAD = frozenset({"-d", "-D", "--delete", "-m", "-M", "--move", "-c", "-C", "--copy", "-f",
                            "--force", "-u", "--set-upstream-to", "--unset-upstream",
                            "--edit-description"})
KUBECTL_READ = frozenset({"get", "describe", "logs", "top", "version", "explain", "api-resources",
                          "api-versions", "cluster-info"})
PY_NAMES = re.compile(r"^(python[0-9.]*|py|pythonw?)(\.exe)?$")


def _program(word: str) -> str:
    name = word.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return name[:-4] if name.endswith(".exe") else name


class _Shell:
    def __init__(self, paths: _Paths, cwd: str | None, vars_: dict[str, str | None] | None = None):
        self.paths = paths
        self.cwd = cwd
        self.vars: dict[str, str | None] = dict(vars_ or {})
        self.stdin: str | None = None  # the heredoc body fed to the current command

    def norm(self, word: str) -> str | None:
        return self.paths.norm(word, self.cwd)

    def scratch(self, word: str) -> bool:
        return self.paths.is_scratch(self.norm(word))

    # one whole command line
    def check(self, text: str, depth: int = 0) -> None:
        if depth > 3:
            raise Unsafe("nested too deep")
        subs: list[str] = []
        for words, redirs in segments(tokenize(text, subs)):
            self.segment(words, redirs)
        for sub in subs:
            _Shell(self.paths, self.cwd, self.vars).check(sub, depth + 1)

    def expand(self, word: str) -> str:
        """``$NAME`` / ``${NAME}`` replaced by a value set earlier in this command line."""
        def sub(m: re.Match) -> str:
            value = self.vars.get(m.group(1) or m.group(2))
            return value if value is not None else m.group(0)
        return re.sub(r"\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)", sub, word)

    def segment(self, words: list[str], redirs: list[tuple[str, str]]) -> None:
        words = [self.expand(w) for w in words]
        for op, target in redirs:
            if op.startswith(">") or op.startswith("&>") or op == "<>":
                if not self.scratch(self.expand(target)):
                    raise Unsafe(f"writes {target}")
        self.stdin = next((t for op, t in reversed(redirs) if op == "<<"), None)  # for `python -`
        assigns = []
        while words and (words[0] in KEYWORDS or re.match(r"^[A-Za-z_]\w*=", words[0])):
            if words[0] not in KEYWORDS:
                assigns.append(words[0])  # VAR=value
            words = words[1:]
        if not words:
            for a in assigns:
                name, value = a.split("=", 1)
                self.vars[name] = None if "$" in value else value
            return
        if len(words[0].split()) > 1:
            words = words[0].split() + words[1:]  # P="powershell -File x"; $P ... (word splitting)
        if words[0] in ENDERS and len(words) == 1:
            return
        if words[0] in ("for", "select"):
            return  # for x in words: data only
        self.command(words)

    def command(self, words: list[str]) -> None:
        prog, args = _program(words[0]), words[1:]
        if prog in ("timeout", "nice", "command", "env", "xargs", "nohup", "stdbuf"):
            self.command_after_wrapper(prog, args)
            return
        if prog in READ_ONLY:
            return
        handler = getattr(self, "cmd_" + prog.replace("-", "_"), None)
        if handler is not None:
            handler(args)
            return
        if PY_NAMES.match(prog):
            self.python(args)
            return
        raise Unsafe(f"unknown program {prog}")

    def command_after_wrapper(self, prog: str, args: list[str]) -> None:
        takes_value = {"timeout": {"-s", "--signal", "-k", "--kill-after"},
                       "xargs": {"-I", "-n", "-P", "-d", "-L", "-s", "-E", "-a", "--max-args",
                                 "--max-procs", "--delimiter"},
                       "nice": {"-n"}, "stdbuf": {"-i", "-o", "-e"}}.get(prog, set())
        rest = list(args)
        while rest and rest[0].startswith("-"):
            flag = rest.pop(0)
            if flag in takes_value and rest:
                rest.pop(0)
        if prog == "timeout" and rest:
            rest.pop(0)  # the duration
        if prog == "env":
            while rest and "=" in rest[0]:
                rest.pop(0)
        if prog == "xargs" and not rest:
            return  # xargs alone runs echo
        if rest:
            self.command(rest)
        elif prog not in ("env",):
            raise Unsafe(f"{prog} with nothing to run")

    # -- programs with rules --
    def cmd_cd(self, args: list[str]) -> None:
        target = next((a for a in args if not a.startswith("-")), "~")
        self.cwd = self.norm(target) if target != "-" else None

    cmd_pushd = cmd_cd

    def cmd_popd(self, args: list[str]) -> None:
        self.cwd = None

    def cmd_mkdir(self, args: list[str]) -> None:
        for a in args:
            if not a.startswith("-"):
                p = self.norm(a)
                if p is None or any(seg in p.casefold().split("/") for seg in PROTECTED_SEGMENTS):
                    raise Unsafe("mkdir there")

    def cmd_touch(self, args: list[str]) -> None:
        self._all_scratch([a for a in args if not a.startswith("-")])

    def cmd_tee(self, args: list[str]) -> None:
        self._all_scratch([a for a in args if not a.startswith("-")])

    def cmd_cp(self, args: list[str]) -> None:
        files = [a for a in args if not a.startswith("-")]
        if len(files) < 2:
            raise Unsafe("cp")
        self._all_scratch(files[-1:])

    def cmd_mv(self, args: list[str]) -> None:
        self._all_scratch([a for a in args if not a.startswith("-")] or ["?"])

    def cmd_rm(self, args: list[str]) -> None:
        if any(a.startswith("-") and ("r" in a.lower() or a == "--recursive") for a in args):
            raise Unsafe("rm -r")
        self._all_scratch([a for a in args if not a.startswith("-")] or ["?"])

    def cmd_sort(self, args: list[str]) -> None:
        for k, a in enumerate(args):
            if a == "-o" or a.startswith("--output"):
                target = a.split("=", 1)[1] if "=" in a else (args[k + 1] if k + 1 < len(args) else "")
                self._all_scratch([target])

    def cmd_sed(self, args: list[str]) -> None:
        in_place = any(a.startswith("--in-place") or (re.match(r"^-[a-zA-Z]*i", a) and not a.startswith("--"))
                       for a in args)
        script_given = any(a in ("-e", "-f") or a.startswith(("--expression", "--file")) for a in args)
        scripts, files, skip = [], [], False
        for k, a in enumerate(args):
            if skip:
                skip = False
                if args[k - 1] == "-e":
                    scripts.append(a)
                continue
            if a in ("-e", "-f"):
                skip = True
            elif a.startswith("-") and a != "-":
                continue
            elif not script_given and not scripts:
                scripts.append(a)
            else:
                files.append(a)
        for s in scripts:
            if re.search(r"(^|[;{}\n]|\d|/|\$)\s*[wWe](\s|$)", s) or re.search(r"/[gpIiM0-9]*w\s", s):
                raise Unsafe("sed writes or runs")
        if in_place:
            self._all_scratch(files or ["?"])

    def cmd_awk(self, args: list[str]) -> None:
        script = next((a for a in args if not a.startswith("-")), "")
        if "-f" in args:
            raise Unsafe("awk -f")
        if re.search(r"system|getline|\|&|\|\s*\"|\"\s*\||\bprintf?\b.*?>", script, re.S):
            raise Unsafe("awk writes or runs")

    cmd_gawk = cmd_awk

    def cmd_find(self, args: list[str]) -> None:
        if any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0",
                     "-fprintf", "-fls") for a in args):
            raise Unsafe("find acts")

    def cmd_git(self, args: list[str]) -> None:
        rest = list(args)
        while rest and rest[0].startswith("-"):
            flag = rest.pop(0)
            if flag == "-C" and rest:
                rest.pop(0)
            elif flag in ("--no-pager", "-P", "--paginate", "--no-optional-locks"):
                continue
            else:
                raise Unsafe(f"git {flag}")
        if not rest:
            return
        sub, sargs = rest[0], rest[1:]
        if sub in GIT_READ:
            if any(a.startswith(("--upload-pack", "--output", "-o")) and sub in ("fetch", "ls-remote", "diff", "log", "show")
                   and not a.startswith("--oneline") for a in sargs):
                raise Unsafe("git option writes")
            return
        if sub == "branch":
            if not set(sargs) & GIT_BRANCH_BAD and (not sargs or set(sargs) & GIT_BRANCH_LIST):
                return
        elif sub == "tag":
            if not sargs or set(sargs) & {"-l", "--list", "--contains", "--points-at", "--merged"}:
                if not set(sargs) & {"-d", "--delete", "-f", "--force", "-a", "-s", "-m"}:
                    return
        elif sub == "remote":
            if not sargs or sargs[0] in ("-v", "--verbose", "get-url", "show"):
                return
        elif sub == "stash":
            if sargs and sargs[0] in ("list", "show"):
                return
        elif sub == "worktree":
            if sargs and (sargs[0] == "list" or (sargs[0] == "add" and not set(sargs) & {"-f", "--force", "-B"})):
                return
        elif sub == "config":
            if set(sargs) & {"--get", "--get-all", "--list", "-l", "--get-regexp"}:
                return
        elif sub == "clone":
            if not any(a.startswith(("-c", "--config", "-u", "--upload-pack", "--template")) for a in sargs):
                return
        elif sub == "reflog":
            if not sargs or sargs[0] == "show" or sargs[0].startswith("-"):
                return
        raise Unsafe(f"git {sub}")

    def cmd_az(self, args: list[str]) -> None:
        path = []
        for a in args:
            if a.startswith("-"):
                break
            path.append(a)
        if not path:
            return
        if path[0] == "rest":
            method = "get"
            for k, a in enumerate(args):
                if a in ("--method", "-m") and k + 1 < len(args):
                    method = args[k + 1].casefold()
                if a in ("--body", "-b"):
                    method = method if "--method" in args or "-m" in args else "post"
            if method == "get":
                return
            raise Unsafe("az rest write")
        last = path[-1]
        if last in ("get-access-token", "get-credentials", "login", "logout"):
            raise Unsafe(f"az {last}")
        if last in ("show", "list", "query", "get", "tail", "version", "logs", "history") or \
                last.startswith(("show-", "list-")) or path == ["version"]:
            return
        raise Unsafe(f"az {' '.join(path)}")

    def cmd_kubectl(self, args: list[str]) -> None:
        words = [a for a in args if not a.startswith("-")]
        if words and (words[0] in KUBECTL_READ or words[:2] in (["config", "get-contexts"],
                                                                ["config", "current-context"],
                                                                ["config", "view"], ["auth", "can-i"])):
            return
        raise Unsafe("kubectl")

    def cmd_sdm(self, args: list[str]) -> None:
        if args and args[0] in ("status", "ls", "version", "help", "connect"):
            return
        raise Unsafe("sdm")

    def cmd_schtasks(self, args: list[str]) -> None:
        """``schtasks /query`` only (Git Bash spells it ``//query``)."""
        flags = [a.lstrip("/").casefold() for a in args if a.startswith("/") or a.startswith("-")]
        if flags and flags[0] == "query" and not {"create", "delete", "change", "run", "end"} & set(flags):
            return
        raise Unsafe("schtasks")

    def cmd_gh(self, args: list[str]) -> None:
        if len(args) >= 2 and args[1] in ("view", "list", "diff", "status", "checks"):
            return
        raise Unsafe("gh")

    def cmd_powershell(self, args: list[str]) -> None:
        rest = list(args)
        while rest:
            flag = rest.pop(0)
            low = flag.casefold()
            if low in ("-noprofile", "-nologo", "-noninteractive", "-nop"):
                continue
            if low in ("-executionpolicy", "-ep") and rest:
                rest.pop(0)
                continue
            if low in ("-file", "-f") and rest:
                if self.paths.is_tool_script(self.norm(rest[0])):
                    return
            raise Unsafe("powershell")
        raise Unsafe("powershell")

    cmd_pwsh = cmd_powershell

    def python(self, args: list[str]) -> None:
        rest = list(args)
        while rest:
            flag = rest.pop(0)
            if flag in ("-I", "-u", "-B", "-E", "-s", "-S", "-q", "-O", "-OO", "-P"):
                continue
            if flag in ("-X", "-W") and rest:
                rest.pop(0)
                continue
            if flag == "-c":
                if rest and python_code_ok(rest[0], self.scratch):
                    return
                raise Unsafe("inline python")
            if flag == "-":  # python - <<'EOF' ... EOF
                if self.stdin is not None and python_code_ok(self.stdin, self.scratch):
                    return
                raise Unsafe("python -")
            if flag == "-m":
                if rest and rest[0] == "json.tool":
                    return
                if rest and rest[0] == "pytest" and self.cwd and _inside(self.cwd, self.paths.tools):
                    return
                raise Unsafe("python -m")
            if flag.startswith("-"):
                raise Unsafe(f"python {flag}")
            script = self.norm(flag)
            if self.paths.is_tool_script(script):
                return
            if self.paths.is_scratch(script) and script and script.endswith(".py"):
                try:
                    if python_code_ok(Path(script).read_text(encoding="utf-8"), self.scratch):
                        return
                except OSError:
                    pass
            raise Unsafe("python script")
        raise Unsafe("python REPL")

    def _all_scratch(self, files: Iterable[str]) -> None:
        for f in files:
            if not self.scratch(f):
                raise Unsafe(f"touches {f}")


# -- entry point -------------------------------------------------------------
def auto_allow(tool: Any, data: Any, *, cwd: Path | str | None = None,
               home: Path | str | None = None) -> bool:
    """Whether a Juno chat may run this tool call without asking Juan."""
    if not isinstance(tool, str) or not isinstance(data, dict):
        return False
    paths = _Paths(home)
    start = Path(cwd).as_posix() if cwd else None
    if tool in SAFE_TOOLS:
        if tool == "Read":
            target = paths.norm(str(data.get("file_path", "")), start) or str(data.get("file_path", ""))
            return not SECRET_RE.search(target.replace("\\", "/"))
        return True
    if tool in EDIT_TOOLS:
        target = data.get("file_path") or data.get("notebook_path")
        return isinstance(target, str) and paths.is_scratch(paths.norm(target, start))
    if tool.startswith(SLACK):
        return tool[len(SLACK):] in SLACK_SAFE
    if tool.startswith(ATLASSIAN):
        return tool[len(ATLASSIAN):] in ATLASSIAN_SAFE
    if tool.startswith(AZURE):
        return tool[len(AZURE):] in AZURE_SAFE
    if tool == "Bash":
        command = data.get("command")
        if not isinstance(command, str) or not command.strip():
            return False
        try:
            _Shell(paths, start).check(command)
        except (Unsafe, RecursionError):
            return False
        return True
    return False


def why_not(tool: str, data: dict, *, cwd: Path | str | None = None,
            home: Path | str | None = None) -> str:
    """The reason a Bash command asks (for tests and the benchmark)."""
    if tool != "Bash":
        return "" if auto_allow(tool, data, cwd=cwd, home=home) else "tool"
    try:
        _Shell(_Paths(home), Path(cwd).as_posix() if cwd else None).check(data.get("command", ""))
    except Unsafe as e:
        return str(e)
    return ""
