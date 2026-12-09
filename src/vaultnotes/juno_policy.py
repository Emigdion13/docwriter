"""What a chat may do without a pop-up.

Juno chats (Slack requests from juno-watch, the chats that carry a hidden
``context``) run with nobody watching.  Juan's rule, 2026-12-07: don't ask him
about reads, tools or Slack posts.  Ask only before a destructive change or
anything that could do harm without supervision.  Since 2026-12-09 Juan's own
chats use the same rules too, except that Slack posts still ask (``posts=False``).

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
import fnmatch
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
                       r"/\.(ssh|aws|azure|kube|gnupg|docker|config/gcloud)(/|$)|\.env$|\.env\.|credentials|"
                       r"application_default|\.git-credentials|\.netrc|\.pgpass|\.vnke)", re.I)
#: Secret names precise enough to check in any word, regex-looking or not.
STRICT_SECRET_RE = re.compile(r"(^|/)\.(ssh|aws|azure|kube|gnupg|docker)(/|$)|\.vnke|id_rsa|id_ed25519|"
                              r"id_ecdsa|mcp-token|\.git-credentials|application_default|\.credentials\.json|"
                              r"(^|/)\.netrc|(^|/)\.pgpass", re.I)
#: Anything that mentions the vaults folder or a key file asks.  VaultNotes refuses the
#: Encrypted vault before this module runs, but by plain substring; a pop-up is the safety
#: net for spellings that slip past it (``vaults/./x``, ``cd vaults && ...``, globs).
NEVER_AUTO_RE = re.compile(r"(^|/)vaults?([/*?\[]|$)|\.vnke|(^|/)encrypt", re.I)
#: The same for inline code, where the folder sits inside quotes: looser on purpose.
NEVER_AUTO_CODE_RE = re.compile(r"vaults?(?![a-z])|\.vnke", re.I)
GLOB_CHARS = frozenset("*?[")


def _pathish(word: str) -> bool:
    """A word that names a place (not a grep pattern or a sentence)."""
    if re.search(r"[|()^+]|\\[.sdwbSDW]|\$$|\.\*[A-Za-z0-9]", word) or re.match(r"^[sy]([/|#,:@!])", word):
        return False  # regex syntax or a sed s/../../ script: a pattern, not a path
    return " " not in word and ("/" in word or "\\" in word or word.startswith((".", "~"))
                                or bool(set(word) & GLOB_CHARS) or NEVER_AUTO_RE.match(word) is not None)


def _names_secret_or_vault(word: str) -> bool:
    """A path-like word naming a secret file or the vaults folder, globs included (``.ss[h]/id_*``)."""
    # exact secret names count in any word, however regex-like it looks (~/+/../.ssh/id_rsa)
    if STRICT_SECRET_RE.search(re.sub(r"[*?\[\]{},'\"]|\$\W?", "", word.replace("\\", "/"))):
        return True
    if re.match(r"^[sy]([/|#,:@!])", word) or re.search(r"[|(+]|\\[.?{}()|+*$\[\]]", word):
        return False  # a sed script, or a regex (a|b, \., \?): not something the shell opens
    w = word.replace("\\", "/")
    # a regex-looking word still counts when it could be a place (.*sh/id_rsa, x/.ssh$)
    if not (_pathish(w) or (" " not in w and ("/" in w or w.startswith((".", "~"))))):
        return False
    # wildcards, braces, unknown $vars and a trailing $ dropped: ~/.ss[h], ~/.ss$@h, .{ssh,},
    # ai-notes.vnke?, id_rsa$ all show their real name.  A leading / so a bare `.ssh` matches too.
    bare = "/" + re.sub(r"[*?\[\]{},]|\$(\{[^}]*\}|[@*#?!$0-9-]|[A-Za-z_]\w*)|\$$", "", w)
    if SECRET_RE.search(w) or SECRET_RE.search(bare) or NEVER_AUTO_RE.search(w) or NEVER_AUTO_RE.search(bare):
        return True
    # a short dot-folder glob (~/.s*/x, ~/.[s]sh) may stand for ~/.ssh
    return bool(set(w) & GLOB_CHARS) and bool(re.search(r"(^|/)\.[A-Za-z]{0,2}[*?\[]|(^|/)id_", w))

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
    if p.startswith("/") and not p.startswith("/dev/"):
        return None  # /etc/..., //server/...: Git Bash's own root, not cwd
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
        # tools/scratch is not here: it holds runnable tools (q.ps1), so writing into it asks.
        # sqlq/logq scratch hold queries and results: writable, and nothing in them runs as a tool.
        self.scratch = [f"{h}/scratch", f"{h}/tools/sqlq/scratch", f"{h}/tools/logq/scratch",
                        f"{h}/AppData/Local/Temp"]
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

    def is_tool_script(self, path: str | None, posts: bool = True) -> bool:
        """One of Juan's tools (query/search/read tools), not a deploy or task-registration script.

        Scratch folders under tools are writable without asking, so nothing in them counts as a
        tool (write + run would be any code at all).  ``posts=False``: Juno's own Slack posting
        scripts (juno-bot) ask too.
        """
        if path is None:
            return False
        if path.casefold() == self.notes_py.casefold():
            return True
        if not _inside(path, self.tools) or self.is_scratch(path):
            return False
        lower = path.casefold()
        if "/vaultnotes-deploy/" in lower or "/node22/" in lower or "/flm-" in lower:
            return False
        if not posts and "/juno-bot/" in lower:
            return False
        name = lower.rsplit("/", 1)[-1]
        # restore_from_notes writes files anywhere; juno_watch starts a headless Juno that posts
        return not re.search(r"deploy|register|schedule|install|uninstall|setup|restore|juno_watch", name)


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
    "vars", "breakpoint", "input", "memoryview", "methodcaller", "attrgetter",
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
    joined = re.sub(r"['\"]\s*\+\s*[rbfu]?['\"]", "", code).replace("\\", "/")
    if SECRET_RE.search(joined) or NEVER_AUTO_CODE_RE.search(joined):
        return False  # '.s'+'sh/id_rsa' too
    consts = _str_consts(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.split(".")[0] not in PY_SAFE_MODULES or a.name.startswith("urllib.request")
                   for a in node.names):
                return False
            # `import os as o` would hide o.remove from the module-object check below
            if any(a.asname and a.asname != a.name.split(".")[0] and a.name.split(".")[0] in PY_MODULE_OBJECTS
                   for a in node.names):
                return False
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module or node.module.split(".")[0] not in PY_SAFE_MODULES \
                    or node.module.startswith("urllib.request"):
                return False
            if any(a.name in PY_BAD_ATTRS or a.name in PY_BAD_NAMES or a.name == "*" for a in node.names):
                return False
            if node.module.split(".")[0] in PY_MODULE_OBJECTS and any(a.asname and a.asname != a.name
                                                                       for a in node.names):
                return False  # `from os import path as p` hides p from the checks above
        elif isinstance(node, ast.Name) and node.id in PY_BAD_NAMES:
            return False
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") or node.attr in PY_BAD_NAMES or \
                    node.attr in PY_MODULE_OBJECTS - {"pathlib"}:  # glob.os.remove, os.path.os
                return False  # also operator.methodcaller, builtins.exec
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
            if fname == "replace" and isinstance(func, ast.Attribute) and len(node.args) < 2:
                return False  # p.replace(target) renames a file; str.replace always takes two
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
        elif c == "$" and text.startswith(("'", '"'), i + 1):
            end = text.find(text[i + 1], i + 2)
            if end < 0 or "\\" in text[i + 2:end]:
                raise Unsafe("$'...' quoting")  # $'\x68' spells any name
            i += 1  # $'abc' is 'abc'; the quote is read next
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


def segments_ops(tokens: list[tuple[str, str]]) -> list[tuple[list[str], list[tuple[str, str]], str, str]]:
    """:func:`segments`, each with the operators just before and after it ('' at the ends)."""
    out: list = []
    words: list[str] = []
    redirs: list[tuple[str, str]] = []
    before = ""
    k = 0
    while k < len(tokens):
        kind, value = tokens[k]
        if kind == "op":
            if words or redirs:
                out.append([words, redirs, before, value])
                before = value
            elif not (value == "\n" and before == "&&"):  # `a &&<newline> b` is still a chain
                before = value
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
        out.append([words, redirs, before, ""])
    return [tuple(x) for x in out]


# -- shell rules -----------------------------------------------------------------
READ_ONLY = frozenset({
    "cat", "head", "tail", "dir", "wc", "uniq", "cut", "tr",
    "echo", "printf", "pwd", "date", "diff", "cmp", "file", "stat", "df", "which", "where",
    "type", "basename", "dirname", "realpath", "readlink", "test", "[", "[[", "]]", "]", "true",
    "false", ":", "jq", "column", "nl", "tac", "rev", "comm", "join", "paste", "fold", "expand",
    "seq", "sleep", "hexdump", "od", "xxd", "strings", "md5sum", "sha256sum", "sha1sum", "cksum",
    "whoami", "hostname", "uname", "unset", "local", "read", "shift",
    "exit", "return", "wait", "ps", "tasklist", "ping", "nslookup", "ipconfig", "getmac",
    "base64", "iconv", "numfmt", "fmt", "sha512sum", "let", "continue", "break",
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


def _sed_s_flags_write(script: str) -> bool:
    """Whether an ``s/a/b/FLAGS`` in a sed script has the ``w FILE`` or ``e`` flag."""
    k, n = 0, len(script)
    while k < n:
        if script[k] == "s" and k + 1 < n and not script[k + 1].isalnum() and script[k + 1] not in " \\\n;":
            delim, j, parts = script[k + 1], k + 2, 0
            while j < n and parts < 2:
                if script[j] == "\\":
                    j += 2
                    continue
                if script[j] == delim:
                    parts += 1
                j += 1
            if parts == 2:
                flags = re.match(r"[A-Za-z0-9]*", script[j:]).group(0)
                if "w" in flags or "e" in flags:
                    return True
                k = j
                continue
        k += 1
    return False


def _program(word: str) -> str:
    name = word.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return name[:-4] if name.endswith(".exe") else name


#: ``VAR=value cmd`` prefixes that can't change what a program runs or loads.
#: (GIT_EXTERNAL_DIFF, GIT_CONFIG_*, PYTHONPATH, LD_PRELOAD... all ask.)
SAFE_ENV_PREFIX = frozenset({
    "PYTHONUTF8", "PYTHONIOENCODING", "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE", "LANG", "LC_ALL",
    "LC_CTYPE", "TZ", "NO_COLOR", "TERM", "COLUMNS", "MSYS_NO_PATHCONV", "MSYS2_ARG_CONV_EXCL",
    "GIT_TERMINAL_PROMPT", "CLAUDE_CODE_USE_VERTEX",
})
#: Bare ``NAME=value`` that changes what later programs run or load (HOME, PATH are exported already).
DANGEROUS_VAR = re.compile(r"^(HOME|PATH|PATHEXT|SHELL|ENV|BASH_ENV|PS4|PROMPT_COMMAND|IFS|CDPATH|COMSPEC|"
                           r"SYSTEMROOT|TEMP|TMP|TMPDIR|APPDATA|LOCALAPPDATA|USERPROFILE|EDITOR|VISUAL|"
                           r"KUBECONFIG|GIT_\w*|PYTHON\w*|LD_\w*|DYLD_\w*|NODE_\w*|PERL\w*|RUBY\w*|"
                           r"BASH_FUNC\w*|SSH_\w*|AZURE_\w*|NPM_\w*)$")
def _env_ok(name: str) -> bool:
    """A ``NAME=`` that can't change what a program runs or loads (tool settings, locale...)."""
    # IFS as a prefix only changes that one program's environment; a bare IFS= still asks
    return name in SAFE_ENV_PREFIX or name == "IFS" or not (DANGEROUS_VAR.match(name) or name.endswith("PAGER")
                                                          or name in ("LESSOPEN", "LESSCLOSE", "BROWSER"))


#: Recursive readers: from the notes root (or above) they would walk the locked vault.
WALKERS = frozenset({"grep", "egrep", "fgrep", "rg", "find", "tree", "ls", "du"})


class _Shell:
    def __init__(self, paths: _Paths, cwd: str | None, vars_: dict[str, str | None] | None = None,
                 posts: bool = True):
        self.paths = paths
        self.cwd = cwd
        self.vars: dict[str, str | None] = dict(vars_ or {})
        self.stdin: str | None = None  # the heredoc body fed to the current command
        self.posts = posts
        self.subshell = False  # a ( ... ) in the line: a cd inside it may not stick
        self.cd_sticks = True  # this segment sits in an unbroken `a && b && ...` chain

    def norm(self, word: str) -> str | None:
        return self.paths.norm(word, self.cwd)

    def scratch(self, word: str) -> bool:
        if "{" in word or "}" in word:
            return False  # brace expansion: scratch/{x,../../elsewhere}
        return self.paths.is_scratch(self.norm(word))

    # one whole command line
    def check(self, text: str, depth: int = 0) -> None:
        if depth > 3:
            raise Unsafe("nested too deep")
        subs: list[str] = []
        tokens = tokenize(text, subs)
        piped = ("op", "|") in tokens or ("op", "&") in tokens or ("op", "|&") in tokens
        grouped = any(t in tokens for t in (("w", "{"), ("w", "while"), ("w", "until"), ("w", "for"),
                                             ("w", "if"), ("w", "case"), ("w", "select")))
        self.subshell = self.subshell or ("op", "(") in tokens or (piped and grouped)
        start = self.cwd
        chain = True
        for words, redirs, before, after in segments_ops(tokens):
            chain = chain and before in ("", "&&")
            conditional = before in ("&&", "||") or bool(words and words[0] in KEYWORDS)
            # A cd sticks only if it surely runs, in this shell, before what follows:
            #   `cd x && a`, `cd x; a` (x exists)                       -> yes
            #   `cd x | a`, `cd x & a`, `cd x || a`                    -> no (subshell / runs on failure)
            #   `false && cd x; a`, `if ..; then cd x; fi; a`          -> no (the cd may be skipped)
            if before in ("|", "&", "|&") or after in ("|", "&", "|&", "||"):
                self.cd_sticks = False
            elif conditional:
                self.cd_sticks = chain and after in ("", "&&")
            else:
                self.cd_sticks = True
            self.segment(words, redirs)
        # $(...) runs where the shell was at that point; after a cd we can't tell where that is
        sub_cwd = self.cwd if self.cwd == start else None
        for sub in subs:
            _Shell(self.paths, sub_cwd, self.vars, self.posts).check(sub, depth + 1)

    def expand(self, word: str) -> str:
        """``$NAME`` / ``${NAME}`` replaced by a value set earlier in this command line."""
        def sub(m: re.Match) -> str:
            value = self.vars.get(m.group(1) or m.group(2))
            return value if value is not None else m.group(0)
        return re.sub(r"\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)", sub, word)

    def segment(self, words: list[str], redirs: list[tuple[str, str]]) -> None:
        words = [self.expand(w) for w in words]
        targets = [self.expand(t) for op, t in redirs if isinstance(t, str) and op != "<<"]
        for k, w in enumerate(words + targets):
            if _names_secret_or_vault(w):
                raise Unsafe("names a secret file or the vaults folder")
            # a glob whose fixed part is the notes root or above may expand into the vault
            # (cat */*/*.md); flags (--include=*.cs), a pattern a program matches itself
            # (find -path '*/bin/*', rg -g) and JMESPath (reviewers[].vote) don't expand
            pattern_arg = 0 < k < len(words) and words[k - 1] in (
                "-name", "-iname", "-path", "-ipath", "-wholename", "-regex", "-iregex", "-g", "--glob",
                "--include", "--exclude", "--exclude-dir", "-not")
            if set(w) & GLOB_CHARS and _pathish(w) and not w.startswith("-") and not pattern_arg \
                    and not re.search(r"\[\]|\[\?|[{}:].*[,:]", w[2:] if re.match(r"^[A-Za-z]:", w) else w):
                if self._glob_reaches_vault(w.replace("\\", "/")):
                    raise Unsafe("a glob from the notes root")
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
                if DANGEROUS_VAR.match(name):
                    raise Unsafe(f"sets {name}")
                self.vars[name] = None if "$" in value else value
            return
        for a in assigns:  # VAR=value cmd: only ones that can't change what cmd runs
            if not _env_ok(a.split("=", 1)[0]):
                raise Unsafe(f"env prefix {a.split('=', 1)[0]}")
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
            if prog == "env" and flag not in ("-i", "--ignore-environment", "-u", "--unset"):
                raise Unsafe(f"env {flag}")  # env -S'prog args' runs whatever it splits out
            if flag in takes_value and rest:
                rest.pop(0)
            elif prog == "env" and flag in ("-u", "--unset") and rest:
                rest.pop(0)
        if prog == "timeout" and rest:
            rest.pop(0)  # the duration
        if prog == "env":
            while rest and "=" in rest[0]:
                if not _env_ok(rest.pop(0).split("=", 1)[0]):
                    raise Unsafe("env VAR=")
        if prog == "xargs" and not rest:
            return  # xargs alone runs echo
        if prog == "xargs" and (_program(rest[0]) not in READ_ONLY or _program(rest[0]) in WALKERS):
            raise Unsafe(f"xargs {rest[0]}")  # stdin adds arguments we never see
        if rest:
            self.command(rest)
        elif prog not in ("env",):
            raise Unsafe(f"{prog} with nothing to run")

    # -- programs with rules --
    def cmd_cd(self, args: list[str]) -> None:
        target = next((a for a in args if not a.startswith("-")), "~")
        new = self.norm(target) if target != "-" else None
        # A cd that fails (`cd nope; rm x`) or sits in a subshell leaves the shell where it was,
        # so later relative paths can't be pinned down.
        if new is None or self.subshell or not self.cd_sticks or not Path(new).is_dir():
            new = None
        self.cwd = new

    cmd_pushd = cmd_cd

    def cmd_set(self, args: list[str]) -> None:
        """``set -euo pipefail`` is fine; ``set -a`` / ``-o allexport`` exports every later NAME=value."""
        for a in args:
            if (a.startswith(("-", "+")) and not a.startswith("--") and "a" in a) or a == "allexport":
                raise Unsafe("set -a")

    def walker(self, prog: str, args: list[str]) -> None:
        """grep -r / rg / find / tree / ls -R: not from the notes root or above (the locked vault)."""
        recursive = prog in ("rg", "find", "tree", "du") or any(
            re.match(r"^-[a-zA-Z]*[rR]", a) or a in ("--recursive", "--dereference-recursive") or
            a.startswith("--directories=recurse") for a in args)
        if not recursive:
            return
        notes = self.paths.home + "/Desktop/VaultNotes"
        places = [a for a in args if not a.startswith("-")]
        if prog in ("grep", "egrep", "fgrep", "rg") and not any(a in ("-e", "-f") for a in args):
            first = next((a for a in args if not a.startswith("-")), None)
            places = [a for a in places if a is not first]  # the first word is the pattern
        # a glob walks from the folder before its first wildcard
        targets = [self.norm(re.split(r"[*?\[]", a)[0].rsplit("/", 1)[0] or ".") if set(a) & GLOB_CHARS
                   else self.norm(a) for a in places] or [self.cwd]
        if any(t is None or _inside(notes, t) for t in targets):
            raise Unsafe(f"{prog} walks the notes root")

    def cmd_grep(self, args: list[str]) -> None:
        self.walker("grep", args)

    def cmd_egrep(self, args: list[str]) -> None:
        self.walker("egrep", args)

    def cmd_fgrep(self, args: list[str]) -> None:
        self.walker("fgrep", args)

    def cmd_rg(self, args: list[str]) -> None:
        self.walker("rg", args)

    def cmd_tree(self, args: list[str]) -> None:
        self.walker("tree", args)

    def cmd_ls(self, args: list[str]) -> None:
        self.walker("ls", args)

    def cmd_du(self, args: list[str]) -> None:
        self.walker("du", args)

    def cmd_export(self, args: list[str]) -> None:
        """``export X=1``: same rule as a ``X=1 cmd`` prefix (GIT_EXTERNAL_DIFF etc. ask)."""
        for a in args:
            if not a.startswith("-") and not _env_ok(a.split("=", 1)[0]):
                raise Unsafe(f"export {a.split('=', 1)[0]}")

    cmd_declare = cmd_typeset = cmd_export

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
        if any(a.startswith(("-t", "--target-directory")) for a in args):
            raise Unsafe("cp -t")
        files = [a for a in args if not a.startswith("-")]
        if len(files) < 2:
            raise Unsafe("cp")
        self._all_scratch(files[-1:])

    def cmd_mv(self, args: list[str]) -> None:
        if any(a.startswith(("-t", "--target-directory")) for a in args):
            raise Unsafe("mv -t")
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
            elif re.match(r"^-[a-zA-Z]*o.", a) and not a.startswith("--"):
                self._all_scratch([a[a.index("o") + 1:]])  # -oFILE, -rnoFILE

    def cmd_sed(self, args: list[str]) -> None:
        in_place = any(a.startswith("--in-place") or (re.match(r"^-[a-zA-Z]*i", a) and not a.startswith("--"))
                       for a in args)
        if any(a == "-f" or a.startswith("--file") or re.match(r"^-[a-zA-Z]*f", a) and not a.startswith("--")
               for a in args):
            raise Unsafe("sed -f")  # the script is in a file we don't read
        args = [x for a in args for x in (("-e", a.split("=", 1)[1]) if a.startswith("--expression=") else (a,))]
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
            if re.search(r"(^|[;{}\n!]|\d|/|\$)\s*[wWe](\s|$)", s) or _sed_s_flags_write(s):
                raise Unsafe("sed writes or runs")
        if in_place:
            self._all_scratch(files or ["?"])

    def cmd_awk(self, args: list[str]) -> None:
        if any(a.startswith(("-f", "-i", "-E", "--file", "--include", "--exec", "--load", "-l", "--source",
                             "-e"))
               for a in args):
            raise Unsafe("awk -f/-i")
        script = " ".join(a for a in args if not a.startswith("-"))  # -v a=1 'BEGIN{...}'
        if re.search(r"system|getline|@include|@load|\bprintf?\b[^;}]*?(?<!\|)\|(?!\|)|\bprintf?\b.*?>|"
                     r"\bfflush\b|\bclose\b", script, re.S):
            raise Unsafe("awk writes or runs")

    cmd_gawk = cmd_awk

    def cmd_find(self, args: list[str]) -> None:
        if any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0",
                     "-fprintf", "-fls") for a in args):
            raise Unsafe("find acts")
        self.walker("find", args)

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
            if any(a.startswith(("--open-files-in-pager", "-O", "--ext-diff", "--textconv", "--exec"))
                   for a in sargs):
                raise Unsafe("git option runs a program")
            if sub == "fetch" and any(":" in a and not a.startswith("-") and "://" not in a for a in sargs):
                raise Unsafe("git fetch into a local branch")
            return
        if sub == "branch":
            positional = [a for a in sargs if not a.startswith("-")]
            query = set(sargs) & {"-l", "--list", "--contains", "--no-contains", "--merged", "--no-merged",
                                  "--points-at", "-a", "-r", "--all", "--remotes"}
            if not set(sargs) & GIT_BRANCH_BAD and (not sargs or set(sargs) & GIT_BRANCH_LIST) \
                    and (not positional or query):
                return
        elif sub == "tag":
            if not sargs or set(sargs) & {"-l", "--list", "--contains", "--points-at", "--merged"}:
                if not set(sargs) & {"-d", "--delete", "-f", "--force", "-a", "-s", "-m"}:
                    return
        elif sub == "remote":
            rest_ = [a for a in sargs if a not in ("-v", "--verbose")]
            if not rest_ or rest_[0] in ("get-url", "show"):
                return
        elif sub == "stash":
            if sargs and sargs[0] in ("list", "show"):
                return
        elif sub == "worktree":
            if sargs and (sargs[0] == "list" or (sargs[0] == "add" and not set(sargs) & {"-f", "--force", "-B"})):
                return
        elif sub == "config":
            flags = [a for a in sargs if a.startswith("-")]
            names = [a for a in sargs if not a.startswith("-")]
            reads = {"--get", "--get-all", "--list", "-l", "--get-regexp"}
            if set(flags) & reads and set(flags) <= reads | {"--global", "--local", "--system",
                                                             "--show-origin", "--name-only"}                     and len(names) <= (2 if "--get-regexp" in flags else 1):
                return  # `git config core.pager x --get` sets, so a value means ask
        elif sub == "clone":
            pos = [a for a in sargs if not a.startswith("-")]
            target = pos[1] if len(pos) > 1 else (self.cwd or "?") + "/x"
            # a clone into tools would be a runnable "tool" from anywhere on the internet
            if not any(a.startswith(("-c", "--config", "-u", "--upload-pack", "--template")) for a in sargs) \
                    and self.scratch(target):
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
                elif a.startswith("--method="):
                    method = a.split("=", 1)[1].casefold()
                if a in ("--body", "-b"):
                    method = method if any(x in ("--method", "-m") or x.startswith("--method=")
                                           for x in args) else "post"
            if any(re.search(r"vault\.azure|/secrets|listkeys|appsettings|connectionstrings|publishxml|"
                             r"listcredentials|/keys", a, re.I) for a in args):
                raise Unsafe("az rest reads secrets")
            if method == "get":
                return
            raise Unsafe("az rest write")
        last = path[-1]
        if last in ("get-access-token", "get-credentials", "login", "logout"):
            raise Unsafe(f"az {last}")
        if any(re.search(r"secret|appsettings|connection-string|keys?$|credential|password|token|"
                         r"publish|sas", p, re.I) for p in path):
            raise Unsafe("az reads secrets")
        if last in ("show", "list", "query", "get", "tail", "version", "logs", "history") or \
                last.startswith(("show-", "list-")) or path == ["version"]:
            return
        raise Unsafe(f"az {' '.join(path)}")

    def cmd_kubectl(self, args: list[str]) -> None:
        words, k = [], 0
        while k < len(args):  # drop flags and their values (-n ns, --context x, -o yaml)
            a = args[k]
            if a.startswith("-"):
                if "=" not in a and a in ("-n", "--namespace", "--context", "-o", "--output", "-l",
                                          "--selector", "-c", "--container", "--kubeconfig", "--cluster",
                                          "--user", "-f", "--filename", "--since", "--tail", "-L"):
                    k += 1
            else:
                words.append(a)
            k += 1
        if any("secret" in w.casefold() for w in words) or "--raw" in args:
            raise Unsafe("kubectl secrets")
        writes = {"delete", "apply", "edit", "patch", "exec", "cp", "scale", "rollout", "replace", "create",
                  "run", "label", "annotate", "drain", "cordon", "uncordon", "taint", "set", "port-forward",
                  "attach", "debug", "expose", "autoscale", "proxy"}
        if set(w.casefold() for w in words) & writes:
            raise Unsafe("kubectl write verb")  # wherever it sits: an unknown flag may eat a word
        if words and (words[0] in KUBECTL_READ or words[:2] in (["config", "get-contexts"],
                                                                ["config", "current-context"],
                                                                ["auth", "can-i"])):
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
                if self.tool_ok(self.norm(rest[0]), rest[1:]):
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
                if rest and python_code_ok(rest[0], self.scratch) and not self._walks_notes(rest[0]):
                    return
                raise Unsafe("inline python")
            if flag == "-":  # python - <<'EOF' ... EOF
                if self.stdin is not None and python_code_ok(self.stdin, self.scratch) \
                        and not self._walks_notes(self.stdin):
                    return
                raise Unsafe("python -")
            if flag == "-m":
                if rest and rest[0] == "json.tool":
                    return
                if rest and rest[0] == "pytest" and self.cwd and _inside(self.cwd, self.paths.tools)                         and not self.paths.is_scratch(self.cwd):
                    return
                raise Unsafe("python -m")
            if flag.startswith("-"):
                raise Unsafe(f"python {flag}")
            script = self.norm(flag)
            if self.tool_ok(script, rest):
                return
            if self.paths.is_scratch(script) and script and script.endswith(".py"):
                try:
                    if python_code_ok(Path(script).read_text(encoding="utf-8"), self.scratch):
                        return
                except OSError:
                    pass
            raise Unsafe("python script")
        raise Unsafe("python REPL")

    def _glob_reaches_vault(self, w: str) -> bool:
        """Whether a glob can match a file inside the vaults folder (``*/*/x`` from the notes root
        does; ``~/.juno*/x`` from home doesn't: too few levels to get there)."""
        head = re.split(r"[*?\[]", w)[0]
        fixed = (head.rsplit("/", 1)[0] or "/") if "/" in head else "."
        where = self.norm(fixed)
        vault = self.paths.home + "/Desktop/VaultNotes/vaults"
        if where is None or not _inside(vault, where) or where.casefold() == vault.casefold():
            return where is not None and where.casefold() == vault.casefold()
        rel = vault[len(where.rstrip("/")) + 1:].split("/")
        rest = (w[len(fixed) + 1:] if "/" in head else w).split("/")
        if "**" in rest:
            return True
        return len(rest) > len(rel) and all(fnmatch.fnmatchcase(r.casefold(), p.casefold())
                                            for r, p in zip(rel, rest))

    def _walks_notes(self, code: str) -> bool:
        """Inline code listing files while the shell sits at the notes root or above (os.walk('.'))."""
        here = self.cwd
        return (here is None or _inside(self.paths.home + "/Desktop/VaultNotes", here)) and \
            bool(re.search(r"\b(walk|glob|iglob|rglob|listdir|scandir|iterdir)\b", code))

    def tool_ok(self, script: str | None, args: list[str]) -> bool:
        """One of Juan's tools, run in a way that only reads (or writes AI-Notes)."""
        if not self.paths.is_tool_script(script, self.posts):
            return False
        lower = (script or "").casefold()
        if lower == self.paths.notes_py.casefold():
            return _notes_py_ok(args)
        if lower.endswith("/websearch/websearch.py") and "fetch" in args:
            return False  # fetch takes any URL, so data could leave in it: the docstring's "web fetches ask"
        return True

    def _all_scratch(self, files: Iterable[str]) -> None:
        for f in files:
            if not self.scratch(f):
                raise Unsafe(f"touches {f}")


def _notes_py_ok(args: list[str]) -> bool:
    """notes.py reads anything; it writes only the AI-Notes space (Plain/Personal are Juan's)."""
    if "--help" in args or "-h" in args:
        return True
    rest = list(args)
    while rest and rest[0].startswith("-"):
        flag = rest.pop(0)
        if flag == "--root" and rest:
            rest.pop(0)
    if not rest:
        return True
    sub = rest[0]
    if sub in ("list", "read", "search", "results", "spaces", "tags", "links", "backlinks"):
        return True
    return sub in ("write", "append", "tag") and len(rest) > 1 and rest[1] == "ai"


# -- entry point -------------------------------------------------------------
#: Slack calls that put words in front of people.  Juan's own chats still ask for these:
#: he is there, and the pop-up is his last look before a post goes out.
SLACK_POSTS = frozenset({"slack_send_message", "slack_schedule_message"})


def auto_allow(tool: Any, data: Any, *, cwd: Path | str | None = None,
               home: Path | str | None = None, posts: bool = True) -> bool:
    """Whether a chat may run this tool call without asking Juan.

    ``posts=False`` (Juan's own chats, 2026-12-09) keeps the Slack-post pop-up;
    everything else follows the same rules as a Juno chat.
    """
    if not isinstance(tool, str) or not isinstance(data, dict):
        return False
    paths = _Paths(home)
    start = Path(cwd).as_posix() if cwd else None
    if tool in SAFE_TOOLS:
        if tool in ("Read", "Grep", "Glob", "LS", "NotebookRead"):
            for key in ("file_path", "path", "pattern", "glob", "notebook_path"):
                value = data.get(key)
                if not isinstance(value, str) or (tool == "Grep" and key == "pattern"):
                    continue  # a Grep pattern is text to look for, not a place
                target = (paths.norm(value, start) or value).replace("\\", "/")
                if SECRET_RE.search(target) or NEVER_AUTO_RE.search(target):
                    return False
            if tool in ("Grep", "Glob") and not data.get("path") and start \
                    and _inside(paths.home + "/Desktop/VaultNotes", start):
                return False  # a search from the notes root would also walk the locked vault
        return True
    if tool in EDIT_TOOLS:
        target = data.get("file_path") or data.get("notebook_path")
        return isinstance(target, str) and paths.is_scratch(paths.norm(target, start))
    if tool.startswith(SLACK):
        name = tool[len(SLACK):]
        return name in SLACK_SAFE and (posts or name not in SLACK_POSTS)
    if tool.startswith(ATLASSIAN):
        return tool[len(ATLASSIAN):] in ATLASSIAN_SAFE
    if tool.startswith(AZURE):
        return tool[len(AZURE):] in AZURE_SAFE
    if tool == "Bash":
        command = data.get("command")
        if not isinstance(command, str) or not command.strip():
            return False
        try:
            _Shell(paths, start, posts=posts).check(command)
        except (Unsafe, RecursionError):
            return False
        return True
    return False


def why_not(tool: str, data: dict, *, cwd: Path | str | None = None,
            home: Path | str | None = None, posts: bool = True) -> str:
    """The reason a Bash command asks (for tests and the benchmark)."""
    if tool != "Bash":
        return "" if auto_allow(tool, data, cwd=cwd, home=home, posts=posts) else "tool"
    try:
        _Shell(_Paths(home), Path(cwd).as_posix() if cwd else None, posts=posts).check(data.get("command", ""))
    except Unsafe as e:
        return str(e)
    return ""
