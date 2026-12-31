"""Offline integration tests using disposable Git repositories and fake GitHub metadata."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import change
import plan
import service as s
import tidy

NAME = "owner/demo"
ID = "20261231T123456Z-abcdef12"
OLD = "2020-01-01T00:00:00Z"


class Project(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root = Path(t.name)
        self.repo, self.remote, self.tmp, self.out = [
            root / n for n in ["local", "remote", "objects", "out"]
        ]
        for path in (self.repo, self.remote, self.tmp, self.out):
            path.mkdir()
        self.out.chmod(0o700)
        self.use(patch.dict(os.environ, {"TMPDIR": str(root)}))
        self.use(
            patch.dict(
                s.ENV,
                {
                    "GIT_AUTHOR_DATE": OLD,
                    "GIT_COMMITTER_DATE": OLD,
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_ALLOW_PROTOCOL": "file",
                },
            )
        )
        self.use(patch.object(s, "remote_url", return_value=str(self.remote)))
        self.use(patch.object(s, "ensure_remote"))
        self.use(patch.object(s, "api", return_value=dict(login="owner")))
        self.use(patch.object(s, "branches", side_effect=self.heads))
        self.use(patch.object(s, "pulls", return_value=[]))
        s.git(self.remote, "init", "-q", "--bare", "-b", "main")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Tester")
        self.git("config", "user.email", "tester@example.invalid")
        self.git("remote", "add", "github", str(self.remote))
        self.first = self.commit("CLAUDE.md", "The live branch is `story/live`.")
        self.git("branch", "completed", self.first)
        self.git("checkout", "-q", "-b", "story/live")
        self.work = self.commit(
            "CURRENT_TASK.md", "Continue Chapter 2. Keep `doc-task`."
        )
        self.new = self.commit("scene", "Scene 2")
        self.git("checkout", "-q", "main")
        self.main = self.commit("readme", "test")
        self.git("push", "-q", "--all", "github")
        self.info = dict(
            id=1,
            full_name=NAME,
            default_branch="main",
            delete_branch_on_merge=False,
            allow_merge_commit=True,
        )
        self.use(patch.object(s, "identity", return_value=self.info))
        self.use(
            patch.object(s, "inventory", return_value=("owner", {NAME: self.info}))
        )
        self.use(patch.object(s, "discover", return_value={NAME: self.repo}))
        self.use(patch.object(s, "activity", return_value=(set(), set())))
        self.args = SimpleNamespace(
            include_local=True,
            intents={},
            keep=[],
            checkout=[],
            restore=self.out,
            repo=[],
        )
        self.pr = dict(
            number=3,
            title="Finish scene",
            draft=False,
            head="topic",
            sha=self.work,
            base="story/live",
            internal=True,
            labels=[],
        )
        self.merged = {}
        (self.repo / "untracked").write_text("do not touch")
        (self.repo / "readme").write_text("my edits")

    def use(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def git(self, *a):
        return s.git(self.repo, *a).strip()

    def commit(self, file, body):
        (self.repo / file).write_text(body)
        self.git("add", file)
        self.git("commit", "-qm", file)
        return self.git("rev-parse", "HEAD")

    def heads(self, *args):
        return {
            item.split()[1]: (item.split()[0], False)
            for item in s.git(
                self.remote,
                "for-each-ref",
                "--format=%(objectname) %(refname:strip=2)",
                "refs/heads",
            ).splitlines()
        }

    def branch(self, b, h):
        s.git(self.remote, "update-ref", "refs/heads/" + b, h)

    def analyze(self, prs=None):
        self.refs = self.heads()
        s.objects(self.repo, self.refs, NAME, self.tmp)
        self.row = plan.analyze(
            self.repo,
            self.tmp,
            self.info,
            self.refs,
            prs or [],
            self.merged,
            self.args.intents.get(NAME, {}),
            self.args.keep,
            include_local=self.args.include_local,
        )
        return {c["branch"]: c["action"] for c in self.row["branches"]}

    def persist(self):
        tidy.save(self.out / "report.json", dict(mode="apply", id=ID, repos=[self.row]))

    def execute(self):
        change.execute(
            self.row,
            self.tmp,
            "owner",
            self.info,
            self.refs,
            self.merged,
            self.args,
            ID,
            self.persist,
            run_dir=self.out.resolve(),
        )

    def test_full_apply_restore_repeat(self):
        self.branch("landed-on-live", self.work)
        self.merged[("landed-on-live", self.work)] = ("story/live", self.new, OLD, 9)
        old = self.heads()
        before = self.git("status", "--porcelain")
        choices = self.analyze()
        self.assertEqual(
            set(b for b in choices if choices[b] == "retire"),
            {"completed", "landed-on-live"},
        )
        self.assertEqual(self.row["target"], "story/live")
        self.execute()
        self.assertEqual(set(self.heads()), {"main", "story/live"})
        self.assertNotIn("completed", s.local_state(self.repo)[0])
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertEqual((self.repo / "readme").read_text(), "my edits")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.main)
        change.restore(self.args)
        change.restore(self.args)
        self.assertEqual(self.heads(), old)
        self.assertEqual(self.git("rev-parse", "refs/heads/completed"), self.first)
        self.assertNotIn("landed-on-live", s.local_state(self.repo)[0])

    def test_pinned_draft_and_dependency(self):
        for b in ["topic", "dependent-base", "release/old", "doc-task", "sibling"]:
            self.branch(b, self.work)
        pr = dict(self.pr, draft=True, base="dependent-base")
        choices = self.analyze([pr])
        self.assertTrue(
            all(
                choices[b] == "keep"
                for b in [
                    "dependent-base",
                    "topic",
                    "release/old",
                    "sibling",
                    "doc-task",
                ]
            )
        )
        self.assertEqual(self.row["pulls"][0]["decision"], "draft")

    def test_unique_work_and_squash(self):
        unique = self.git(
            "commit-tree",
            self.git("rev-parse", "HEAD^{tree}"),
            "-p",
            self.first,
            "-m",
            "different",
        )
        self.git("push", "github", unique + ":refs/heads/different")
        self.branch("squashed", unique)
        self.merged[("squashed", unique)] = ("main", self.main, OLD, 7)
        self.merged[("different", self.first)] = ("main", self.main, OLD, 5)
        choices = self.analyze()
        self.assertEqual(choices["different"], "review")
        self.assertEqual(choices["squashed"], "retire")

    def test_archive_fetched_objects_survive_temp(self):
        tree = self.git("rev-parse", "HEAD^{tree}")
        h = s.git(
            self.remote,
            "-c",
            "user.name=remote",
            "-c",
            "user.email=t@example.invalid",
            "commit-tree",
            tree,
            "-p",
            self.first,
            "-m",
            "squash me",
        ).strip()
        self.branch("squashed", h)
        self.merged[("squashed", h)] = ("main", self.main, OLD, 7)
        self.assertEqual(self.analyze()["squashed"], "retire")
        self.execute()
        import shutil

        shutil.rmtree(self.tmp)
        self.assertEqual(self.git("cat-file", "-t", h), "commit")
        change.restore(self.args)
        self.assertEqual(self.heads()["squashed"][0], h)

    def test_worktree_and_matching_detached_tip(self):
        self.git("worktree", "add", "-q", "--detach", str(self.out / "wt"), self.first)
        self.assertEqual(self.analyze()["completed"], "keep")

    def test_changed_head_rejected_by_lease(self):
        self.branch("second", self.work)
        self.merged[("second", self.work)] = ("story/live", self.new, OLD, 9)
        self.analyze()
        self.branch("completed", self.main)
        with self.assertRaises(s.Stop):
            change.push(
                self.repo,
                NAME,
                [b for b in self.row["branches"] if b["action"] == "retire"],
            )
        self.assertEqual(self.heads()["completed"][0], self.main)
        self.assertIn("second", self.heads())

    def test_late_pr_blocks_delete(self):
        self.analyze()
        s.pulls.return_value = [dict(self.pr, base="completed", draft=True)]
        with self.assertRaises(s.Stop):
            self.execute()
        self.assertIn("completed", self.heads())

    def test_restore_never_clobbers_new_branch(self):
        self.analyze()
        self.execute()
        self.branch("completed", self.new)
        with self.assertRaises(s.Stop):
            change.restore(self.args)
        self.assertEqual(self.heads()["completed"][0], self.new)

    def test_lock_and_local_divergence(self):
        self.analyze()
        with change.sync_lock(), self.assertRaises(s.Stop):
            self.execute()
        self.git("branch", "-f", "completed", self.new)
        with self.assertRaises(s.Stop):
            self.execute()
        self.assertIn("completed", self.heads())

    def test_hold_names_and_new_remote_pointer(self):
        for name in (
            "do_not_delete",
            "wip_fix",
            "keep_this",
            "blocked_change",
            "old-pointer",
        ):
            self.branch(name, self.work)
            if name != "old-pointer":
                self.merged[(name, self.work)] = ("story/live", self.new, OLD, 10)
        self.assertEqual(
            [b for b, v in self.analyze().items() if v == "retire"], ["completed"]
        )

    def test_restore_unborn_worktree(self):
        self.analyze()
        self.execute()
        self.git(
            "worktree", "add", "--orphan", "-b", "completed", str(self.out / "new")
        )
        with self.assertRaises(s.Stop):
            change.restore(self.args)
        self.assertNotIn("completed", self.heads())

    def test_merge_gates(self):
        self.branch("topic", self.work)
        status = dict(
            state="OPEN",
            isDraft=False,
            isCrossRepository=False,
            headRefName="topic",
            headRefOid=self.work,
            baseRefName="story/live",
            baseRefOid=self.new,
            reviewDecision="APPROVED",
            mergeStateStatus="CLEAN",
            mergeable="MERGEABLE",
            labels=[],
            title=self.pr["title"],
            statusCheckRollup=[
                dict(__typename="CheckRun", status="COMPLETED", conclusion="SUCCESS")
            ],
        )
        with patch.object(s, "run", return_value=json.dumps(status)):
            self.assertTrue(plan.ready(NAME, self.pr, self.new))
        for k, v in [
            ("statusCheckRollup", []),
            ("reviewDecision", None),
            ("isDraft", True),
            ("baseRefOid", self.main),
            ("statusCheckRollup", [dict(__typename="StatusContext", state="PENDING")]),
        ]:
            with patch.object(s, "run", return_value=json.dumps({**status, k: v})):
                self.assertFalse(plan.ready(NAME, self.pr, self.new))

    def test_selected_merge(self):
        topic = self.git(
            "commit-tree",
            self.git("rev-parse", "HEAD^{tree}"),
            "-p",
            self.new,
            "-m",
            "finish",
        )
        self.git("push", "github", topic + ":refs/heads/topic")
        self.pr["sha"] = topic
        self.args.intents = {NAME: {3: topic}}
        self.args.keep = ["completed"]
        s.pulls.side_effect = lambda name: [dict(self.pr)]
        with (
            patch.object(plan, "ready", return_value=True),
            patch.object(s, "live_tip", side_effect=[self.new, self.main]),
        ):
            import inspect_history

            self.analyze([dict(self.pr)])
            inspect_history.enrich(self.row, self.tmp, self.refs)
            self.assertEqual(self.row["pulls"][0]["decision"], "merge")
            s.api.side_effect = lambda endpoint, *a: (
                dict(login="owner")
                if endpoint == "user"
                else dict(merged=True, sha=self.main)
            )
            self.execute()
            self.assertIn("sha=" + topic, s.api.call_args.args)
            self.assertIn("Verified PR", self.row["events"][-1])

    def test_local_is_opt_in_even_if_already_landed(self):
        self.args.include_local = False
        self.assertEqual(self.analyze()["completed"], "keep")

    def test_tracking_self_and_dependants(self):
        self.git("branch", "--set-upstream-to=github/completed", "completed")
        self.assertNotIn("completed", s.local_state(self.repo, True)[2])
        self.git("branch", "--track", "dependent", "github/completed")
        self.assertIn("completed", s.local_state(self.repo, True)[2])
        self.assertEqual(self.analyze()["completed"], "keep")

    def test_remote_with_slash(self):
        self.git("remote", "add", "project/archive", str(self.remote))
        self.git("fetch", "project/archive")
        self.git("branch", "--set-upstream-to=project/archive/completed", "main")
        self.assertIn("completed", s.local_state(self.repo, True)[2])
        self.assertEqual(self.analyze()["completed"], "keep")

    def test_recent_event_stops_apply(self):
        self.analyze()
        s.activity.return_value = ({"completed"}, set())
        with self.assertRaises(s.Stop):
            self.execute()
        self.assertIn("completed", self.heads())

    def test_backup_target_must_be_private_and_unlinked(self):
        self.analyze()
        self.out.chmod(0o755)
        with self.assertRaises(s.Stop):
            self.execute()
        self.out.chmod(0o700)
        target = self.repo / "absent"
        (self.out / "demo.bundle").symlink_to(target)
        with self.assertRaises(s.Stop):
            self.execute()
        self.assertFalse(target.exists())
        self.assertEqual(self.heads(), self.refs)

    def test_bundle_verification_failure_blocks_writes(self):
        self.analyze()
        with patch.object(
            change, "verify_bundle", side_effect=s.Stop("damaged backup")
        ):
            with self.assertRaises(s.Stop):
                self.execute()
        self.assertEqual(self.heads(), self.refs)
        self.assertFalse(self.git("for-each-ref", "refs/github-tidy/"))

    def test_review_drift(self):
        import copy

        self.analyze()
        before = copy.deepcopy(self.row)
        tidy.require_match(before, self.row)
        for b in self.row["branches"]:
            if b["action"] == "retire":
                b["sha"] = self.main
        with self.assertRaises(s.Stop):
            tidy.require_match(before, self.row)
        altered = copy.deepcopy(before)
        altered["anchors"]["main"] = self.work
        with self.assertRaises(s.Stop):
            tidy.require_match(before, altered)

    def test_extra_integration_and_selection(self):
        child = self.git(
            "commit-tree",
            self.git("rev-parse", "HEAD^{tree}"),
            "-p",
            self.new,
            "-m",
            "joined",
        )
        self.git(
            "push", "github", child + ":refs/heads/beta", child + ":refs/heads/landed"
        )
        self.analyze()
        args = (
            self.repo,
            self.tmp,
            self.info,
            self.refs,
            [],
            {("landed", child): ("beta", child, OLD, 7)},
            {},
            [],
        )
        row = plan.analyze(
            *args, include_local=True, integration="beta", only=["landed"]
        )
        self.assertEqual(
            [b["branch"] for b in row["branches"] if b["action"] == "retire"],
            ["landed"],
        )
        self.assertEqual(row["target"], "story/live")
        with self.assertRaises(s.Stop):
            plan.analyze(*args, integration="missing")
        with self.assertRaises(s.Stop):
            plan.analyze(*args, integration="completed")
        with self.assertRaises(s.Stop):
            plan.analyze(*args, integration="main")

    def test_no_change_is_only_advisory(self):
        import inspect_history

        unique = self.git(
            "commit-tree",
            self.git("rev-parse", self.new + "^{tree}"),
            "-p",
            self.first,
            "-m",
            "same files",
        )
        self.git("push", "github", unique + ":refs/heads/unique")
        old = self.git("show-ref")
        self.analyze()
        inspect_history.enrich(self.row, self.tmp, self.refs)
        branch = next(b for b in self.row["branches"] if b["branch"] == "unique")
        self.assertEqual(branch["comparisons"]["story/live"]["result"], "no net change")
        self.assertEqual(branch["action"], "review")
        self.assertEqual(old, self.git("show-ref"))

    def test_deep_keeps_but_explains_local_work(self):
        import inspect_history

        self.git("switch", "-qc", "new-feature")
        self.commit("map", "new map")
        self.git("push", "github", "new-feature")
        self.args.include_local = False
        self.assertEqual(self.analyze()["new-feature"], "keep")
        inspect_history.enrich(self.row, self.tmp, self.refs)
        feature = next(b for b in self.row["branches"] if b["branch"] == "new-feature")
        self.assertIn("map", feature["comparisons"]["story/live"]["paths"])
        self.assertEqual(feature["action"], "keep")
        self.assertIn(
            "`new-feature`", tidy.summary(dict(id=ID, mode="preview", repos=[self.row]))
        )

    def test_offline_demo(self):
        import demo

        with (
            patch.object(s, "api", side_effect=AssertionError("network")),
            patch.object(s, "config", side_effect=AssertionError("settings")),
        ):
            row = demo.example()
        self.assertEqual(
            [b["branch"] for b in row["branches"] if b["action"] == "retire"],
            ["feature/trail-search"],
        )
        unresolved = next(b for b in row["branches"] if b["action"] == "review")
        self.assertEqual(unresolved["comparisons"]["main"]["paths"], ["units.txt"])
        self.assertEqual(row["pulls"][0]["decision"], "draft")

    def test_csv_quotes_formula_names(self):
        import csv

        self.analyze()
        self.row["branches"][0]["branch"] = "=SUM(3,4)"
        tidy.write_decisions(self.out, {"repos": [self.row]})
        with (self.out / "branches.csv").open() as f:
            self.assertTrue(list(csv.reader(f))[1][1].startswith("'="))

    def test_cli_rejects_unspecified_apply(self):
        import contextlib
        import io
        import sys

        for args in (
            ["--apply"],
            [NAME, "--merge", "owner/demo#0@" + self.first],
            [NAME, "--merge", "owner/demo#" + "1" * 10000 + "@" + self.first],
            ["owner/../demo"],
            ["owner/demo/extra"],
            ["--ap", NAME],
            ["--only", "work"],
            ["--restore", "run", "--deep"],
        ):
            with (
                self.subTest(args=args),
                patch.object(sys, "argv", ["github-tidy", *args]),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    tidy.options()

    def test_merge_selector_exact(self):
        import sys

        with patch.object(
            sys, "argv", ["github-tidy", NAME, "--merge", NAME + "#123@" + self.first]
        ):
            self.assertEqual(tidy.options().intents, {NAME: {123: self.first}})

    def test_directory_boundaries(self):
        import local_paths

        with self.assertRaises(ValueError):
            local_paths.directory("relative", absolute=True)
        with self.assertRaises(ValueError):
            local_paths.directory(self.out / ".GIT" / "config")
        with (
            patch.object(Path, "home", return_value=Path("/sandbox/home")),
            patch.object(Path, "cwd", return_value=Path("/sandbox/project")),
        ):
            with self.assertRaises(ValueError):
                local_paths.directory("/sandbox/home-other")
        link = self.out / "outside"
        link.symlink_to(Path("/"), target_is_directory=True)
        with self.assertRaises(ValueError):
            local_paths.directory(link)
        shared = self.out / "shared"
        shared.mkdir(mode=0o700)
        shared.chmod(0o777)
        with self.assertRaises(ValueError):
            local_paths.writable_directory(shared / "dist")
        with (
            self.assertRaises(ValueError),
            patch.dict(os.environ, {"TMPDIR": str(shared)}),
            change.sync_lock(),
        ):
            self.fail("unsafe temporary directory")

    def test_settings_link_rejected(self):
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.out)}):
            path = self.out / "github-tidy/config.json"
            path.parent.mkdir()
            path.symlink_to(self.repo / "readme")
            with self.assertRaises(s.Stop):
                s.config()

    def test_private_config_and_urls(self):
        for url in (
            "https://github.com/owner/demo",
            "git@github.com:owner/demo.git",
            "ssh://git@github.com/owner/demo.git",
        ):
            self.assertEqual(s.repo_name(url), NAME)
        self.assertIsNone(s.repo_name("https://example.invalid/owner/demo"))
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.out)}):
            p = self.out / "github-tidy/config.json"
            p.parent.mkdir()
            p.write_text('{"checkouts":["relative/path"]}')
            with self.assertRaises(s.Stop):
                s.config()
            p.write_text(json.dumps({"checkouts": [str(self.repo)]}))
            self.assertEqual(s.config()["checkouts"], [str(self.repo)])

    def test_private_cli_preview_apply_recover(self):
        import contextlib
        import io
        import sys

        self.info.update(
            owner=dict(login="owner"),
            visibility="private",
            private=True,
            archived=False,
            disabled=False,
            is_template=False,
            fork=False,
            permissions=dict(push=True),
        )
        self.use(patch.object(s, "config", return_value={}))
        self.use(patch.object(s, "delivered", return_value={}))
        self.addCleanup(os.umask, os.umask(0))

        def invoke(*args):
            os.umask(0)
            with (
                patch.object(sys, "argv", ["github-tidy", NAME, *args]),
                contextlib.redirect_stdout(io.StringIO()) as logs,
            ):
                self.assertEqual(tidy.main(), 0, logs.getvalue())
            return logs.getvalue()

        before = self.heads()
        options = ("--out", str(self.out), "--deep", "--include-local")
        preview = Path(invoke(*options).splitlines()[0])
        self.assertEqual(self.heads(), before)
        apply = Path(
            invoke(*options, "--apply", "--reviewed", str(preview)).splitlines()[0]
        )
        self.assertNotIn("completed", self.heads())
        self.assertEqual(len(list(apply.glob("*.bundle"))), 1)
        for directory in (preview, apply):
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            for file in directory.iterdir():
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
                if file.suffix != ".bundle":
                    self.assertNotIn("Continue Chapter 2", file.read_text())
        invoke("--restore", str(apply))
        self.assertEqual(self.heads(), before)

    def test_saved_text_is_opt_in_and_does_not_change_decisions(self):
        marker = "fixture-private-note"
        self.analyze([dict(self.pr, title=marker, labels=[marker], draft=True)])
        self.row["recent"] = [marker]
        self.row["context"]["story/live"]["README.md"] = marker * 3
        for branch in self.row["branches"]:
            branch["subject"] = marker
        report = dict(id=ID, mode="read-only preview", repos=[self.row])
        private = tidy.for_disk(report)
        self.assertNotIn(marker, json.dumps(private))
        self.assertNotIn(marker, tidy.summary(private))
        tidy.write_decisions(self.out, private)
        self.assertNotIn(marker, (self.out / "branches.csv").read_text())
        tidy.require_match(private["repos"][0], self.row)
        self.assertIn(marker, tidy.summary(tidy.for_disk(report, True)))
        self.assertEqual(self.row["pulls"][0]["labels"], [marker])

    def test_live_output_stays_outside_checkouts(self):
        link = self.out / "alias"
        link.symlink_to(self.repo, target_is_directory=True)
        for path in (link, self.repo / "deep" / "reports", self.repo / ".git"):
            with self.assertRaises(s.Stop):
                tidy.output_folder(path, ID)
            self.assertFalse((path / ID).exists())

    def test_subprocess_diagnostics_are_private(self):
        import subprocess

        marker = "fixture-sensitive-diagnostic"
        result = subprocess.CompletedProcess(["gh"], 1, stderr=marker)
        with patch.object(s.subprocess, "run", return_value=result):
            with self.assertRaises(s.Stop) as err:
                s.run("gh", "api", marker)
            self.assertNotIn(marker, str(err.exception))
        with patch.object(
            s.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["git", marker], 1),
        ):
            with self.assertRaises(s.Stop) as err:
                s.run("git", marker)
            self.assertNotIn(marker, str(err.exception))

    def test_scope_rejects_public_forks_and_other_owners(self):
        info = dict(
            full_name=NAME,
            owner=dict(login="owner"),
            private=True,
            visibility="private",
            fork=False,
            archived=False,
            disabled=False,
            is_template=False,
            permissions=dict(push=True),
        )
        self.assertTrue(s.writable(info, NAME, "owner"))
        for override in (
            dict(visibility="public"),
            dict(private=False),
            dict(fork=True),
            dict(owner=dict(login="someone-else")),
            dict(archived=True),
            dict(disabled=True),
            dict(is_template=True),
            dict(permissions=dict(push=False)),
        ):
            self.assertFalse(s.writable(dict(info, **override), NAME, "owner"))


class Packaging(unittest.TestCase):
    def test_release_ignores_private_files_and_metadata(self):
        from zipfile import ZipFile

        import package_release as package

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in package.FILES:
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text('version="%(prog)s 1.2.3"')
            for name in (
                "config.json",
                "report.md",
                ".env",
                "backup.bundle",
                "personal.txt",
            ):
                (root / name).write_text("SYNTHETIC_PRIVATE_VALUE")
            archive = package.build(root, root / "out")
            with ZipFile(archive) as z:
                self.assertEqual(
                    sorted(z.namelist()),
                    sorted("github-tidy/" + f for f in package.FILES),
                )
                self.assertFalse(z.comment)
                for item in z.infolist():
                    self.assertFalse(item.extra or item.comment)
                    self.assertNotIn(b"SYNTHETIC_PRIVATE_VALUE", z.read(item))
            self.assertEqual(
                archive.read_bytes(), package.build(root, root / "repeat").read_bytes()
            )
            with self.assertRaises(FileExistsError):
                package.build(root, root / "out")

    def test_release_rejects_links(self):
        import package_release as package

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / package.FILES[0]
            source.parent.mkdir(parents=True, exist_ok=True)
            private = root / "private"
            private.write_text("SYNTHETIC_PRIVATE_VALUE")
            for link in (source.symlink_to, source.hardlink_to):
                link(private)
                with self.assertRaisesRegex(ValueError, package.FILES[0]):
                    package.build(root, root / "out")
                self.assertFalse((root / "out").exists())
                source.unlink()


if __name__ == "__main__":
    unittest.main(verbosity=2)
