"""PreToolUse (Bash): refuse a `git push` of this repo whose commits don't bump the version.

The same file lives in the backend and the frontend repo; it checks pushes of the repo it sits in, wherever the push
is run from (`cd Backend && git push`, `git -C Frontend push`, or inside the repo), so the parent folder's settings
can run both copies. Pushes that only touch docs or Claude config (*.md, .claude/) need no bump.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# Where each repo keeps its version, and the line that holds it.
VERSION_FILES = [
    ("package.json", re.compile(r'^\s*"version"\s*:')),  # frontend
    ("app/main.py", re.compile(r'^\s*version\s*=')),  # backend (FastAPI app version = API version)
]
SEGMENT = re.compile(r"&&|\|\||;|\n")
CD = re.compile(r"""^cd\s+(?:"([^"]+)"|'([^']+)'|(\S+))\s*$""")
GIT_PUSH = re.compile(r"\bgit\b(?:\s+-C\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+)))?(?:\s+-\S+)*\s+push\b")
EXEMPT = re.compile(r"(^\.claude/|\.md$)")


def git(cwd: Path, *args: str) -> str | None:
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def pushed_repos(command: str, cwd: Path) -> list[Path]:
    """The directories each `git push` in the command runs in, following `cd` and `git -C`."""
    here, found = cwd, []
    for part in SEGMENT.split(command):
        part = part.strip()
        if match := CD.match(part):
            here = (here / os.path.expanduser(next(g for g in match.groups() if g))).resolve()
        elif match := GIT_PUSH.search(part):
            target = next((g for g in match.groups() if g), None)
            found.append((here / target).resolve() if target else here)
    return found


def problem() -> str | None:
    upstream = git(REPO, "rev-parse", "--abbrev-ref", "@{u}") or "origin/main"
    if git(REPO, "rev-parse", "--verify", "--quiet", upstream) is None:
        return None  # nothing to compare with (new branch or no remote yet)
    if not git(REPO, "rev-list", f"{upstream}..HEAD"):
        return None  # nothing to push
    changed = (git(REPO, "diff", "--name-only", f"{upstream}..HEAD") or "").splitlines()
    if all(EXEMPT.search(path) for path in changed):
        return None
    for path, line in VERSION_FILES:
        if (REPO / path).exists():
            diff = git(REPO, "diff", "-U0", f"{upstream}..HEAD", "--", path) or ""
            if any(l.startswith("+") and not l.startswith("+++") and line.search(l[1:]) for l in diff.splitlines()):
                return None
            current = next((l.strip() for l in (REPO / path).read_text().splitlines() if line.search(l)), "?")
            return (
                f"Push of {REPO.name} refused: the commits being pushed ({upstream}..HEAD) don't bump the version "
                f"in {path} (now `{current}`).\n"
                "Bump it in the commit that makes the change, not in a separate commit (`git commit --amend` if that\n"
                "commit isn't pushed yet), then push again:\n"
                "- patch (x.y.Z) for fixes, minor (x.Y.0) for new features, major (X.0.0) for breaking API changes;\n"
                f"- one line in {path};\n"
                "- a backend bump: also update the API version the frontend README names (Frontend/README.md).\n"
                "Docs-only and .claude/-only pushes need no bump."
            )
    return None


payload = json.load(sys.stdin)
command = (payload.get("tool_input") or {}).get("command", "")
if "push" not in command:
    sys.exit(0)
cwd = Path(payload.get("cwd") or os.getcwd())
for target in pushed_repos(command, cwd):
    root = git(target, "rev-parse", "--show-toplevel")
    if root and Path(root).resolve() == REPO and (reason := problem()):
        print(reason, file=sys.stderr)
        sys.exit(2)
