"""Isolated Git worktree provisioning for `oa swarm` (treehouse or native git worktree)."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WorktreeInfo:
    path: Path
    branch: str
    tool: str  # "git" | "treehouse" | "none"


def default_worktrees_root() -> Path:
    return Path.home() / ".local" / "state" / "omarchy-automation" / "worktrees"


def _run(cmd: list[str], *, cwd: Path | None = None, timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        res = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return res.returncode, res.stdout.strip(), res.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def resolve_repo_root(repo_dir: Path) -> Path:
    rc, out, _ = _run(["git", "rev-parse", "--show-toplevel"], cwd=repo_dir, timeout=5.0)
    if rc == 0 and out:
        return Path(out).resolve()
    return repo_dir.resolve()


def _should_use_treehouse(repo_root: Path, tool: str) -> bool:
    if tool == "treehouse":
        return shutil.which("treehouse") is not None
    if tool == "auto":
        return shutil.which("treehouse") is not None and (repo_root / "treehouse.toml").is_file()
    return False


def create_worktree(
    repo_dir: Path,
    worker_id: str,
    *,
    tool: str = "auto",
    branch: str | None = None,
    base: str = "HEAD",
    worktrees_root: Path | None = None,
) -> WorktreeInfo:
    """Provision an isolated worktree for worker_id, or return repo_dir when tool=='none'."""
    repo_root = resolve_repo_root(repo_dir)
    mode = (tool or "auto").strip().lower()
    if mode == "none":
        return WorktreeInfo(path=repo_root, branch="", tool="none")
    if mode not in ("auto", "git", "treehouse"):
        raise ValueError(f"unknown worktree tool {tool!r}; expected auto, git, treehouse, or none")

    branch_name = branch or f"swarm/{worker_id}"
    if _should_use_treehouse(repo_root, mode):
        root = worktrees_root or default_worktrees_root()
        rc, out, err = _run(["treehouse", "--root", str(root), "get", "--branch", branch_name], cwd=repo_root)
        if rc == 0 and out:
            last_line = out.splitlines()[-1].strip()
            wt_path = Path(last_line)
            if wt_path.is_dir():
                return WorktreeInfo(path=wt_path.resolve(), branch=branch_name, tool="treehouse")
        if mode == "treehouse":
            raise RuntimeError(f"treehouse failed (rc={rc}): {err or out}")

    root = (worktrees_root or default_worktrees_root()) / repo_root.name
    root.mkdir(parents=True, exist_ok=True)
    wt_path = root / worker_id
    rc, out, err = _run(["git", "worktree", "add", "-b", branch_name, str(wt_path), base], cwd=repo_root)
    if rc != 0:
        raise RuntimeError(f"git worktree add failed: {err or out}")
    return WorktreeInfo(path=wt_path.resolve(), branch=branch_name, tool="git")


def remove_worktree(
    repo_dir: Path,
    worktree_path: Path,
    *,
    tool: str = "auto",
    force: bool = False,
) -> dict[str, object]:
    """Remove a previously provisioned worktree safely (no-op for tool=='none' or missing path)."""
    if tool == "none":
        return {"removed": False, "reason": "in_place"}
    if not worktree_path.exists():
        return {"removed": False, "reason": "missing"}
    repo_root = resolve_repo_root(repo_dir)
    if tool == "treehouse" and shutil.which("treehouse") is not None:
        cmd = ["treehouse", "return", str(worktree_path)]
        rc, out, err = _run(cmd, cwd=repo_root)
        if rc == 0:
            return {"removed": True, "tool": "treehouse"}
        if not force:
            raise RuntimeError(f"treehouse return failed: {err or out}")
    cmd = ["git", "worktree", "remove", *(["--force"] if force else []), str(worktree_path)]
    rc, out, err = _run(cmd, cwd=repo_root)
    if rc != 0:
        raise RuntimeError(f"git worktree remove failed: {err or out}")
    return {"removed": True, "tool": "git"}
