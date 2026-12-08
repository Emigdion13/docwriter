"""juno_policy: what a Juno chat runs without asking Juan, and what still asks."""
from __future__ import annotations

import pytest

from vaultnotes.juno_policy import auto_allow, python_code_ok

HOME = "C:/Users/JuanNunez"
CWD = "C:/Users/JuanNunez/Desktop/VaultNotes"
MEM = "C:/Users/JuanNunez/.claude/projects/C--Users-JuanNunez-Desktop-VaultNotes/memory"


def bash(command: str, cwd: str = CWD) -> bool:
    return auto_allow("Bash", {"command": command}, cwd=cwd, home=HOME)


SAFE_BASH = [
    # the two pop-ups in Juan's screenshots, 2026-12-07
    f'cat "{MEM}/accuracy-over-speed.md"; echo ===; grep -rn -i "holding\\|auditor" '
    "C:/Users/JuanNunez/tools/juno-watch/*.py | head -30",
    f'cd "{MEM}" && for f in unattended-agent-juno.md support-agent-team.md; do echo "=== $f"; cat "$f"; done',
    "cd /c/Users/JuanNunez/repos/vaultnotes && PYTHONUTF8=1 .venv/Scripts/python notes.py --root "
    "'C:\\Users\\JuanNunez\\Desktop\\VaultNotes' list ai 2>&1 | grep -i 3677",
    "cd C:/Users/JuanNunez/tools/logq && python logq.py run -s overview -p customer=TUFTS --since 3d 2>&1 | head -40",
    "powershell -NoProfile -ExecutionPolicy Bypass -File C:/Users/JuanNunez/tools/sqlq/q.ps1 "
    "-SqlFile C:/Users/JuanNunez/scratch/agents/q.sql -Database TokenAuth -Timeout 60 2>&1 | head -60",
    "mkdir -p C:/Users/JuanNunez/scratch/agents && cd C:/Users/JuanNunez/scratch/agents && cat > q.kql <<'EOF'\n"
    "traces | where message has \"$(rm -rf /)\" | take 5\nEOF\npython C:/Users/JuanNunez/tools/logq/logq.py run -f q.kql",
    "sdm status 2>&1 | grep -i -E \"tokenauth|epicweb\" | head",
    "cd C:/Users/JuanNunez/repos/EpicHandler && git show origin/production:Foo.cs | sed -n '185,260p'; "
    "git grep -n -i enum origin/production -- '*.cs' | head -20",
    "git -C C:/Users/JuanNunez/repos/PriorAuth log --oneline origin/production -5",
    "cd C:/Users/JuanNunez/repos/TokenAuth; for c in a1 b2; do m=$(git rev-list --ancestry-path $c..origin/production "
    "| tail -1); echo \"$c $(git show -s --format=%cI $m)\"; done",
    'python -I -c "import datetime as d; print(d.date(2026,12,5).strftime(\'%a\'), round(8/196198*100, 4))"',
    "cd C:/Users/JuanNunez/scratch/post-audit && sed -i 's#a#b#' 50ff978e20178153.json && rm -f old-check.sql",
    "P=C:/Users/JuanNunez/repos/vaultnotes/.venv/Scripts/python.exe; G=C:/Users/JuanNunez/tools/claude-hooks/"
    "post_audit_gate.py; $P $G --hash < C:/Users/JuanNunez/scratch/post-audit/x.txt",
    'P="powershell -NoProfile -ExecutionPolicy Bypass -File C:/Users/JuanNunez/tools/sqlq/q.ps1"\n'
    "$P -SqlFile C:/Users/JuanNunez/scratch/a.sql -Database TokenAuth 2>&1 | head",
    "echo \"VERTEX=$CLAUDE_CODE_USE_VERTEX\"",
    "az repos pr show --id 27522 --org https://dev.azure.com/verata --query title",
    "kubectl get pods -n dataingest | grep tufts",
    "ls /tmp && cat /tmp/x.json > /dev/null",
    "awk 'NR<=4 || /Failed/' C:/Users/JuanNunez/scratch/a.txt",
    # 2026-12-07 replay: per-tenant SQL through q.ps1, and Python that writes only into scratch
    "powershell -NoProfile -ExecutionPolicy Bypass -File C:/Users/JuanNunez/tools/sqlq/q.ps1 "
    "-SqlFile C:/Users/JuanNunez/scratch/3345/golive.sql -Datasource tokenauth-prod-wellspanhealth-ro 2>&1 | head -60",
    "cd C:/Users/JuanNunez/scratch/3721 && python - <<'EOF'\nimport re\ns=open('v71.ps1').read()\n"
    "s=re.sub('a','b',s)\nopen('v71b.ps1','w').write(s)\nEOF",
    "mkdir -p /c/Users/JuanNunez/scratch/post-audit/3703 && python -I -c \"\nimport csv\n"
    "ids=[r['Id'] for r in csv.DictReader(open(r'C:/Users/JuanNunez/scratch/3703/rows.csv'))]\n"
    "open(r'C:/Users/JuanNunez/scratch/post-audit/3703/spot.sql','w').write(','.join(ids))\"",
    "python -c \"import json\nfp=r'C:/Users/JuanNunez/scratch/post-audit/x.json'\n"
    "json.dump({'a':1},open(fp,'w',encoding='utf-8'))\"",
    "python - <<'EOF'\nwith open('C:/Users/JuanNunez/scratch/a.txt', 'w') as f:\n    f.write('x')\nEOF",
    "schtasks //query //fo CSV //nh 2>/dev/null | grep -iv Microsoft | head -40",
    "schtasks /query /tn \"Claude - juno-bot\" /v /fo LIST",
    "mkdir -p C:/Users/JuanNunez/tools/logq/scratch && cat > C:/Users/JuanNunez/tools/logq/scratch/t.kql <<'EOF'\n"
    "traces | take 1\nEOF",
]

RISKY_BASH = [
    "rm -rf C:/Users/JuanNunez/repos/PriorAuth",
    "rm -r C:/Users/JuanNunez/scratch/agents",
    "rm C:/Users/JuanNunez/scratch/*.sql",
    "cd C:/Users/JuanNunez/scratch && rm ../repos/x.cs",
    "git push origin main",
    "git -C C:/Users/JuanNunez/repos/PriorAuth reset --hard origin/production",
    "git checkout -- .",
    "git commit -am wip",
    "git branch -D feature/x",
    "git -c core.pager='rm -rf ~' log",
    f"echo '- rule' >> {MEM}/MEMORY.md",
    "echo x > C:/Users/JuanNunez/.claude/settings.json",
    "cat a | tee C:/Users/JuanNunez/.bashrc",
    "sed -i 's/a/b/' C:/Users/JuanNunez/tools/sqlq/sqlguard.ps1",
    "cd C:/Users/JuanNunez/tools/sqlq && sed -i '2d' sqlguard.ps1",
    "sed -n '1p;w /c/Users/JuanNunez/.bashrc' a.txt",
    "find . -name '*.tmp' -delete",
    "find . -exec rm {} \\;",
    "echo $(rm -rf C:/Users/JuanNunez/repos)",
    "ls `rm x`",
    "cat <<EOF\n$(rm x)\nEOF",
    "ls; rm notes.md",
    "ls | xargs rm",
    "bash -c 'ls'",
    "curl https://example.com/?q=patient",
    "powershell -Command Remove-Item x",
    "powershell -File C:/Users/JuanNunez/tools/vaultnotes-deploy/deploy.ps1 -Wait",
    "az group delete -n rg-prod",
    "az account get-access-token",
    "az rest --method post --url https://management.azure.com/x",
    "kubectl delete pod x",
    "python -c \"import shutil; shutil.rmtree('C:/Users/JuanNunez/repos')\"",
    "python -c \"open('C:/Users/JuanNunez/.bashrc','w').write('x')\"",
    "python -c \"__import__('os').system('rm -rf ~')\"",
    "python -c \"import os; os.remove('notes.md')\"",
    "python -c \"from pathlib import Path; Path('a').unlink()\"",
    "python C:/Users/JuanNunez/scratch/does-not-exist.py",
    "P=rm; $P notes.md",
    "env rm notes.md",
    "awk 'BEGIN{system(\"rm x\")}'",
    "awk '{print $0 \";\" > (\"out\" NR)}' a.sql",
    "unknowntool --do-things",
    "echo x > C:/Users/JuanNunez/scratch/../.claude/x",
    # hand-written connection scripts skip the sqlq read-only guard: still ask
    "powershell -NoProfile -ExecutionPolicy Bypass -File C:/Users/JuanNunez/scratch/3345/golive1207.ps1",
    # Python writes outside scratch, or to a path it can't pin down
    "cd C:/Users/JuanNunez/repos/vaultnotes && python - <<'EOF'\nopen('notes.py','w').write('')\nEOF",
    "python - <<'EOF'\nopen('C:/Users/JuanNunez/.bashrc','a').write('x')\nEOF",
    "python - <<'EOF'\nfp='C:/Users/JuanNunez/scratch/a'\nfp='C:/Users/JuanNunez/.bashrc'\nopen(fp,'w')\nEOF",
    "python - <<'EOF'\nfor fp in ['C:/Users/JuanNunez/.bashrc']:\n    open(fp,'w')\nEOF",
    "python - <<'EOF'\nimport sys\nopen(sys.argv[1],'w').write('x')\nEOF",
    "python - <<'EOF'\nfrom pathlib import Path\nPath('C:/Users/JuanNunez/.bashrc').open('w').write('x')\nEOF",
    "python - <<'EOF'\nimport io\nio.FileIO('C:/Users/JuanNunez/.bashrc','w')\nEOF",
    "python - <<EOF\nopen('$HOME/.bashrc','w')\nEOF",
    "python - <<'EOF'\nopen('C:/Users/JuanNunez/scratch/../.claude/settings.json','w')\nEOF",
    "python -",
    "cd C:/Users/JuanNunez/scratch && python -c \"import os; os.chdir('..'); open('x','w')\"",
    "schtasks /delete /tn x /f",
    "schtasks /query /tn x; schtasks /run /tn x",
    "schtasks /create /tn x /tr calc.exe /sc once /st 00:00",
    "schtasks",
]


@pytest.mark.parametrize("command", SAFE_BASH)
def test_safe_shell_commands_run_without_asking(command: str) -> None:
    assert bash(command), command


@pytest.mark.parametrize("command", RISKY_BASH)
def test_risky_shell_commands_still_ask(command: str) -> None:
    assert not bash(command), command


@pytest.mark.parametrize("tool, data", [
    ("Read", {"file_path": f"{MEM}/MEMORY.md"}),
    ("Grep", {"pattern": "x"}),
    ("Agent", {"prompt": "audit", "subagent_type": "post-auditor"}),
    ("ToolSearch", {"query": "select:x"}),
    ("Write", {"file_path": "C:\\Users\\JuanNunez\\scratch\\post-audit\\draft.txt", "content": "x"}),
    ("Edit", {"file_path": "C:/Users/JuanNunez/tools/sqlq/scratch/pt.sql"}),
    ("mcp__plugin_slack_slack__slack_send_message", {"channel_id": "C1", "message": "hi"}),
    ("mcp__plugin_slack_slack__slack_read_thread", {}),
    ("mcp__atlassian__getJiraIssue", {}),
    ("mcp__azure__monitor", {}),
])
def test_safe_tools_run_without_asking(tool: str, data: dict) -> None:
    assert auto_allow(tool, data, cwd=CWD, home=HOME)


@pytest.mark.parametrize("tool, data", [
    ("Edit", {"file_path": f"{MEM}/MEMORY.md"}),
    ("Write", {"file_path": "C:/Users/JuanNunez/tools/juno-watch/juno_watch.py"}),
    ("Write", {"file_path": "C:/Users/JuanNunez/repos/PriorAuth/Epic/Program.cs"}),
    ("Write", {"file_path": "C:/Users/JuanNunez/scratch/../.claude/settings.json"}),
    ("Write", {"file_path": "relative.txt"}),
    ("Read", {"file_path": "C:/Users/JuanNunez/AppData/Local/VaultNotes/ai-notes.vnkey"}),
    ("mcp__atlassian__createJiraIssue", {}),
    ("mcp__atlassian__addOrEditJiraIssueComment", {}),
    ("mcp__atlassian__executeWrite", {}),
    ("mcp__plugin_slack_slack__slack_create_conversation", {}),
    ("mcp__plugin_slack_slack__slack_complete_file_upload", {}),
    ("mcp__azure__keyvault", {}),
    ("WebFetch", {"url": "https://example.com"}),
    ("PowerShell", {"command": "Get-ChildItem"}),
    ("SomeNewTool", {}),
])
def test_risky_or_unknown_tools_still_ask(tool: str, data: dict) -> None:
    assert not auto_allow(tool, data, cwd=CWD, home=HOME)


def test_inline_python_reads_and_computes_only() -> None:
    assert python_code_ok("import json,collections\nd=json.load(open('a.json'))\nprint(collections.Counter(d))")
    assert python_code_ok("s='a-b'.replace('-', '_'); xs=[1,2]; xs.remove(1)")
    assert not python_code_ok("open('a', 'a').write('x')")
    assert not python_code_ok("import subprocess")
    assert not python_code_ok("import os; os.rename('a', 'b')")
    assert not python_code_ok("eval('1')")
    assert not python_code_ok("().__class__.__bases__")
    assert not python_code_ok("from pathlib import Path; Path('a').replace('b')")
    assert not python_code_ok("not python (")
