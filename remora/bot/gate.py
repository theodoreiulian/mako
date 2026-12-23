"""Deploy gate for the weekly review: decides, without any AI, whether the reviewer's working tree
may go live. Always executed from the release that is currently running, never from the code under
review, and this file is itself on the protected side."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import guardrails

ALLOWED = (
    r"remora/bot/strategy\.json", r"remora/bot/policy\.py", r"remora/crash/[\w/]+\.py", r"remora/analysis/[\w/]+\.py",
    r"remora/weekend_scan\.py", r"remora/(calibration|ranker)\.json", r"docs/reviews/[\w.-]+\.md",
    r"tests/(?!test_bot|conftest)[\w-]+\.py",
)
POLICY_IMPORTS = {"__future__", "datetime", "numpy", "math", "typing", "statistics"}


def changed_files(repo: Path) -> list[str]:
    out = subprocess.run(["git", "status", "--porcelain", "-uall", "--no-renames", "-z"], cwd=repo, check=True, capture_output=True, text=True).stdout
    return sorted(line[3:] for line in out.split("\0") if line)


def path_problems(files: list[str]) -> list[str]:
    return [f"{f} may not be changed by a review" for f in files if not any(re.fullmatch(p, f) for p in ALLOWED)]


def policy_problems(src: str) -> list[str]:
    """policy.py runs inside the engine process, which holds the API keys: keep it pure."""
    out = []
    for node in ast.walk(ast.parse(src)):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or "."] if isinstance(node, ast.ImportFrom) else []
        if isinstance(node, ast.ImportFrom) and node.level:
            names = ["relative import"]
        out += [f"policy.py imports {n}" for n in names if n.split(".")[0] not in POLICY_IMPORTS]
        if isinstance(node, ast.Name) and node.id in ("open", "exec", "eval", "compile", "__import__", "globals", "getattr"):
            out.append(f"policy.py uses {node.id}()")
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            out.append(f"policy.py touches {node.attr}")
    return out


def check(repo: Path, python: str, smoke: bool = True) -> dict:
    """{ok, code_changed, files, problems}. Runs the test suite and one real scan when code changed."""
    files = changed_files(repo)
    problems = path_problems(files)
    reviews = [f for f in files if f.startswith("docs/reviews/")]
    code = [f for f in files if not f.startswith("docs/")]
    if not reviews:
        problems.append("no report was written to docs/reviews/")
    for f in files:
        if (repo / f).is_symlink():
            problems.append(f"{f} is a symlink")
    if not problems:
        try:
            problems += guardrails.violations(json.loads((repo / "remora/bot/strategy.json").read_text()))
            problems += policy_problems((repo / "remora/bot/policy.py").read_text())
        except (ValueError, SyntaxError, OSError) as exc:
            problems.append(f"unreadable: {exc}")
    if code and not problems:
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "PYTHONPATH": str(repo), "REMORA_BOT_DIR": f"{tmp}/bot", "REMORA_DATA_DIR": f"{tmp}/data"}
            r = subprocess.run([python, "-m", "pytest", "-q", "-x"], cwd=repo, env=env, capture_output=True, text=True, timeout=1200)
            if r.returncode:
                problems.append("tests fail:\n" + r.stdout[-1500:])
            elif smoke:
                for kind in ("weekly", "sunday"):
                    out = Path(tmp) / f"{kind}.gz"
                    r = subprocess.run([python, "-m", "remora.bot", "scan-worker", kind, "--equity", "125", "--held", "0", "--out", str(out)],
                                       cwd=repo, env=env, capture_output=True, text=True, timeout=1800)
                    if r.returncode or not out.exists():
                        problems.append(f"a real {kind} scan fails with this code:\n" + r.stderr[-1500:])
    return {"ok": not problems, "code_changed": bool(code), "files": files, "problems": problems}
