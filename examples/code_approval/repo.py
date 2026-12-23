"""The plant's git repo, holding one PLC program. ``main`` is the released version.

A hook refuses every push to ``main``. Only the gateway moves it, on the server, after a person signs.
The agent has its own clone and can push proposals to ``agent/*`` branches.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

PROGRAM = "JamDetect.st"
MAIN = "refs/heads/main"
HOOK = """#!/bin/sh
if [ "$1" = refs/heads/main ]; then
  echo "main only moves when a person signs for the change" >&2
  exit 1
fi
"""


class GitError(Exception):
    pass


def _git(cwd: Path, *args: str, stdin: str | None = None, author: str = "Plant") -> str:
    # Leave the user's own git setup out of it: no signing, hooks, aliases or inherited GIT_DIR.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": "demo@example.com",
            "GIT_COMMITTER_NAME": author, "GIT_COMMITTER_EMAIL": "demo@example.com"}
    done = subprocess.run(["git", *args], cwd=cwd, env=env, input=stdin and stdin.encode(), capture_output=True,
                          check=False)
    if done.returncode:
        raise GitError(done.stderr.decode(errors="replace").strip() or f"git {args[0]} failed")
    return done.stdout.decode()


@dataclass
class Repo:
    server: Path  # bare; what the plant trusts
    agent: Path   # the agent's clone

    @classmethod
    def create(cls, folder: Path, program: str) -> Repo:
        repo = cls(folder / "plant.git", folder / "agent")
        _git(folder, "init", "-q", "--bare", "-b", "main", str(repo.server))
        repo._commit_on_server(program, "Released program", None)
        hook = repo.server / "hooks" / "update"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(HOOK)
        hook.chmod(0o755)
        _git(folder, "clone", "-q", str(repo.server), str(repo.agent))
        return repo

    def _commit_on_server(self, program: str, message: str, parent: str | None, author: str = "Plant") -> str:
        blob = _git(self.server, "hash-object", "-w", "--stdin", stdin=program).strip()
        tree = _git(self.server, "mktree", stdin=f"100644 blob {blob}\t{PROGRAM}\n").strip()
        commit = _git(self.server, "commit-tree", tree, "-m", message, *(["-p", parent] if parent else []),
                      author=author).strip()
        _git(self.server, "update-ref", MAIN, commit)
        return commit

    async def head(self) -> str:
        return (await asyncio.to_thread(_git, self.server, "rev-parse", "--verify", MAIN)).strip()

    async def program(self, commit: str) -> str:
        """The program at a commit, or nothing if that commit removed it."""
        listed = await asyncio.to_thread(_git, self.server, "ls-tree", "--name-only", commit, "--", PROGRAM)
        return await asyncio.to_thread(_git, self.server, "show", f"{commit}:{PROGRAM}") if listed.strip() else ""

    async def parents(self, commit: str) -> list[str]:
        return (await asyncio.to_thread(_git, self.server, "rev-list", "--parents", "-n1", commit)).split()[1:]

    async def changed(self, before: str, after: str) -> str:
        """What a move between two commits touches, with file modes, as git reports it."""
        return (await asyncio.to_thread(_git, self.server, "diff-tree", "-r", "--no-renames", before, after)).strip()

    async def release(self, before: str, after: str) -> None:
        """Move main, only if it is still where it was. Git does the compare and the swap in one step."""
        await asyncio.to_thread(_git, self.server, "update-ref", MAIN, after, before)

    async def agent_branch(self, program: str, message: str) -> str:
        """The agent commits on top of main and pushes a branch. Returns the commit."""
        def work() -> str:
            _git(self.agent, "fetch", "-q", "origin", "main")
            _git(self.agent, "checkout", "-q", "--detach", "FETCH_HEAD")
            (self.agent / PROGRAM).write_text(program, newline="\n")
            _git(self.agent, "commit", "-q", "-a", "-m", message, author="Agent")
            commit = _git(self.agent, "rev-parse", "HEAD").strip()
            _git(self.agent, "push", "-q", "origin", f"HEAD:refs/heads/agent/{commit[:10]}")
            return commit
        return await asyncio.to_thread(work)

    async def agent_push_to_main(self, commit: str) -> None:
        """The agent tries to release its own work. The hook raises GitError."""
        await asyncio.to_thread(_git, self.agent, "push", "origin", f"{commit}:{MAIN}")

    async def edit_on_server(self, program: str) -> str:
        """Someone with access to the server changes main without asking anybody."""
        return await asyncio.to_thread(
            self._commit_on_server, program, "Quick fix", await self.head(), "Someone on the server")
