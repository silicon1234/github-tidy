"""A real disposable history with synthetic GitHub metadata. No gh or network."""

import os
import tempfile
from pathlib import Path

import inspect_history
import plan
import service as s


def example():
    with tempfile.TemporaryDirectory(prefix="github-tidy-demo-") as tmp:
        path = Path(tmp)
        checkout, store = path / "checkout", path / "objects"
        checkout.mkdir()
        store.mkdir()
        old = s.ENV
        stamp = "2020-01-01T00:00:00Z"
        s.ENV = dict(
            old,
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_DATE=stamp,
            GIT_COMMITTER_DATE=stamp,
            GIT_ALLOW_PROTOCOL="file",
        )
        try:

            def git(*a):
                return s.git(checkout, *a).strip()

            git("init", "--template=", "-q", "-b", "main")
            git("config", "user.name", "Example")
            git("config", "user.email", "demo@example.invalid")

            def commit(file, text, title):
                (checkout / file).write_text(text + "\n")
                git("add", "--", file)
                git("commit", "-qm", title)
                return git("rev-parse", "HEAD")

            root = commit(
                "README.md",
                "# Trail Guide\nPlan a route, even without a connection.",
                "Start route planner",
            )
            done = commit("search.txt", "Search by trail name", "Add trail search")
            main = commit("units.txt", "kilometres", "Use metric distances")
            git("switch", "-qc", "work", root)
            draft = commit("offline.txt", "cache maps", "Offline map draft")
            conflict = commit("units.txt", "miles", "Use miles in distance labels")
            git("switch", "-q", "main")
            git("branch", "-D", "work")
            refs = {
                b: (h, False)
                for b, h in [
                    ("main", main),
                    ("feature/trail-search", done),
                    ("feature/maps", draft),
                    ("experiment/units", conflict),
                ]
            }
            name = "example/trail-guide"
            repo = s.objects(checkout, refs, name, store)
            pulls = [
                dict(
                    number=9,
                    title="Cache maps for offline trips",
                    draft=True,
                    head="feature/maps",
                    sha=draft,
                    base="main",
                    internal=True,
                    labels=[],
                )
            ]
            info = dict(
                id=1,
                full_name=name,
                default_branch="main",
                delete_branch_on_merge=False,
                allow_merge_commit=True,
            )
            merged = {("feature/trail-search", done): ("main", done, stamp, 7)}
            row = plan.analyze(checkout, repo, info, refs, pulls, merged, {}, [])
            row["checkout"] = "(disposable demo)"
            inspect_history.enrich(row, repo, refs)
            return row
        finally:
            s.ENV = old
