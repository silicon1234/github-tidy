"""Mutating operations. Keep local recovery refs outside the sync job's branch namespace."""

import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

import local_paths
import plan
import service as s


@contextmanager
def sync_lock():
    tmp = os.environ.get("TMPDIR") or "/tmp"
    if not os.path.isabs(tmp):
        raise s.Stop("TMPDIR must be absolute")
    lock = local_paths.writable_directory(tmp) / "repo-sync.lock.d"
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        raise s.Stop("Repo sync or another cleanup is active. No lock was removed.")
    try:
        yield
    finally:
        lock.rmdir()


def transaction(path, lines):
    if lines:
        s.git(
            path,
            "update-ref",
            "--no-deref",
            "--stdin",
            stdin="start\n" + "\n".join(lines) + "\nprepare\ncommit\n",
        )


def verify_bundle(repo, destination, candidates):
    """Create a self-contained archive of the selected tips before any mutation."""
    expected = {"refs/heads/" + c["branch"]: c["sha"] for c in candidates}
    if not expected or destination.is_symlink() or destination.exists():
        raise s.Stop("Missing candidates or backup already exists")
    # repo is the isolated bare store, never the source checkout.
    transaction(repo, [f"create {ref} {h}" for ref, h in expected.items()])
    s.git(
        repo,
        "bundle",
        "create",
        str(destination),
        "--stdin",
        stdin="".join(ref + "\n" for ref in expected),
        timeout=900,
    )
    with tempfile.TemporaryDirectory(prefix="tidy-verify-") as sandbox:
        s.git(sandbox, "init", "--bare", "--template=", "-q")
        s.git(sandbox, "bundle", "verify", str(destination), timeout=900)
        lines = s.git(
            sandbox, "bundle", "unbundle", str(destination), timeout=900
        ).splitlines()
        if {item.split()[1]: item.split()[0] for item in lines} != expected:
            raise s.Stop("Backup tips differ from the reviewed set")
        transaction(sandbox, [f"create {ref} {h}" for ref, h in expected.items()])
        s.git(sandbox, "fsck", "--connectivity-only", "--no-dangling", timeout=900)


def backup(path, repo, ident, candidates):
    prefix = "refs/github-tidy/" + ident + "/"
    refs = {prefix + c["branch"]: c["sha"] for c in candidates}
    # Some heads only exist in the temporary object store. Transfer those objects
    # locally, without changing any working tree, HEAD, or remote-tracking ref.
    transaction(repo, [f"create {ref} {oid}" for ref, oid in refs.items()])
    s.git(
        path,
        "fetch",
        "--no-tags",
        "--no-write-fetch-head",
        "--no-recurse-submodules",
        "--no-auto-maintenance",
        "--atomic",
        str(Path(repo).resolve()),
        prefix + "*:" + prefix + "*",
    )
    seen = {
        item.split()[1]: item.split()[0]
        for item in s.git(
            path, "for-each-ref", "--format=%(objectname) %(refname)", prefix
        ).splitlines()
    }
    if seen != refs:
        raise s.Stop("Archive readback failed")
    for h in set(refs.values()):
        s.git(path, "cat-file", "-e", h + "^{commit}")
    return prefix


def push(path, name, candidates, restore_from=None):
    # No bare --force. Every ref has a specific expected OID (or must be absent).
    leases, specs = [], []
    for c in candidates:
        ref = "refs/heads/" + c["branch"]
        expected = "" if restore_from else c["sha"]
        leases.append("--force-with-lease=" + ref + ":" + expected)
        specs.append((restore_from + c["branch"] if restore_from else "") + ":" + ref)
    if specs:
        s.git(
            path, "push", "--porcelain", "--atomic", *leases, s.remote_url(name), *specs
        )


def safe_local(path, candidates, include_local=False):
    local, active, tracked, tips, trees = s.local_state(path, include_local)
    for tree in trees:
        root = s.git(tree, "rev-parse", "--absolute-git-dir").strip()
        if any(
            (Path(root) / f).exists()
            for f in (
                "rebase-merge",
                "rebase-apply",
                "MERGE_HEAD",
                "CHERRY_PICK_HEAD",
                "REVERT_HEAD",
                "BISECT_START",
                "sequencer",
            )
        ):
            raise s.Stop("Local Git operation in progress")
    for c in candidates:
        b, h = c["branch"], c["sha"]
        if (
            b in active | tracked
            or h in tips
            or local.get(b) != (h if c["local"] else None)
        ):
            raise s.Stop("Changed or active local branch " + b)


def snapshot(row, login, info):
    name = row["name"]
    latest = s.identity(name, login)
    if (
        info["id"] != latest["id"]
        or latest["default_branch"] != row["default"]
        or s.api("user")["login"] != login
    ):
        raise s.Stop("Account or repository changed")
    s.ensure_remote(Path(row["checkout"]), name)
    return latest


def execute(row, repo, login, info, refs, merged, args, ident, persist, *, run_dir):
    name, path = row["name"], Path(row["checkout"])
    candidates = [c for c in row["branches"] if c["action"] == "retire"]
    # Deep comparisons are local evidence, not part of GitHub PR identity.
    prs = [
        {k: v for k, v in p.items() if k != "comparisons"}
        for p in row["pulls"]
        if p["decision"] == "merge"
    ]
    include_local = getattr(args, "include_local", False)
    if not candidates and not prs:
        return
    row["events"] = []
    row["repo_id"] = info["id"]

    def record(message):
        row["events"].append(message)
        persist()

    if candidates:
        # Use only the private folder created by this invocation. Recheck it
        # just before handing committed history to Git.
        folder = local_paths.writable_directory(run_dir)
        if folder != run_dir or folder.stat().st_mode & 0o077:
            raise s.Stop("The backup folder changed or is no longer private")
        project = name.partition("/")[2]
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", project) or project in (
            ".",
            "..",
        ):
            raise s.Stop("Invalid repository name for backup")
        destination = folder / (project + ".bundle")
        verify_bundle(repo, destination, candidates)
        row["bundle"] = destination.name
        record(
            f"Restored and verified {len(candidates)} tips from {destination.name} in an empty repository"
        )
    with sync_lock():
        if candidates:
            safe_local(path, candidates, include_local)
            row["archive"] = backup(path, repo, ident, candidates)
            record(
                f"Verified {len(candidates)} local recovery refs under "
                + row["archive"]
            )
        latest = snapshot(row, login, info)
        current = s.branches(name)
        if current != refs:
            raise s.Stop(
                "Branch inventory changed during review. No remote changes attempted."
            )
        fresh = s.pulls(name)
        recent, mentioned = s.activity(name, current)
        check = plan.analyze(
            path,
            repo,
            latest,
            current,
            fresh,
            merged,
            args.intents.get(name, {}),
            args.keep,
            include_local=include_local,
            integration=getattr(args, "integration", None),
            only=getattr(args, "only", ()),
            recent=recent,
            referenced=mentioned,
        )
        if (
            row["anchors"] != check["anchors"]
            or not check["certain"]
            or candidates != [b for b in check["branches"] if b["action"] == "retire"]
            or prs != [p for p in fresh if p["decision"] == "merge"]
        ):
            raise s.Stop("Eligibility changed. No remote changes attempted.")
        if candidates:
            safe_local(path, candidates, include_local)
            record("Attempting atomic retirement with exact tip leases")
            push(path, name, candidates)
            after = s.branches(name)
            if any(c["branch"] in after for c in candidates):
                raise s.Stop(
                    "Remote retirement could not be verified. Check the recovery refs."
                )
            if any(after.get(b) != refs[b] for b in row["anchors"]):
                raise s.Stop(
                    "Remote retirement sent but a retained target changed. Check GitHub."
                )
            row["retired_count"] = len(candidates)
            record(f"Confirmed removal of {len(candidates)} remote branch names")
            safe_local(path, candidates, include_local)
            lines = [
                "delete refs/heads/" + c["branch"] + " " + c["sha"]
                for c in candidates
                if c["local"]
            ]
            transaction(path, lines)
            remaining = s.local_state(path)[0]
            if any(c["branch"] in remaining for c in candidates):
                raise s.Stop("A local branch remains or was recreated")
            row["local_count"] = len(lines)
            record(
                f"Archived {len(lines)} corresponding local branches outside the sync namespace"
            )
        # Re-evaluate each PR on the actual new base. Never retarget a PR or
        # override repository rules. A changed base can invalidate CI or review.
        expected = row["anchors"][row["target"]]
        for p in prs:
            latest = snapshot(row, login, info)
            fresh = s.pulls(name)
            live = next((v for v in fresh if v["number"] == p["number"]), None)
            local, active, _, tips, _ = s.local_state(path)
            if (
                not live
                or live != {k: v for k, v in p.items() if k != "decision"}
                or p["sha"] in tips
                or plan.merge_reason(
                    live,
                    row["target"],
                    True,
                    local,
                    active,
                    fresh,
                    refs,
                    latest,
                    args.intents.get(name, {}).get(p["number"]),
                )
                or s.live_tip(name, p["base"]) != expected
                or not plan.ready(name, p, expected)
            ):
                raise s.Stop(f"PR #{p['number']} changed or is no longer ready")
            record(
                f"Attempting PR #{p['number']} at {p['sha']} into {p['base']} at {expected}"
            )
            result = s.api(
                f"repos/{name}/pulls/{p['number']}/merge",
                "-X",
                "PUT",
                "-f",
                "sha=" + p["sha"],
                "-f",
                "merge_method=merge",
            )
            if not result.get("merged") or s.live_tip(name, p["base"]) != result["sha"]:
                raise s.Stop("Merge outcome uncertain. Check GitHub before retrying.")
            expected = result["sha"]
            row.setdefault("merged_numbers", []).append(p["number"])
            record(f"Verified PR #{p['number']} merged at {expected}")


def restore(args):
    data = json.loads((args.restore / "report.json").read_text())
    ident = data["id"]
    if not re.fullmatch(r"\d{8}T\d{6}Z-[a-f0-9]{8}", ident) or data["mode"] != "apply":
        raise s.Stop("Expected an apply run")
    login, owned = s.inventory()
    paths = s.discover(args.checkout)
    prefix = "refs/github-tidy/" + ident + "/"
    available = {r["name"] for r in data["repos"] if r.get("archive")}
    if not available or set(args.repo) - available:
        raise s.Stop("No matching recoverable branch batch in this run")
    with sync_lock():
        for row in data["repos"]:
            name = row["name"]
            if not row.get("archive") or (args.repo and name not in args.repo):
                continue
            path = paths[name]
            if (
                path != Path(row["checkout"])
                or row["archive"] != prefix
                or owned[name]["id"] != row["repo_id"]
            ):
                raise s.Stop("Recovery repository mismatch")
            snapshot(row, login, owned[name])
            remote = s.branches(name)
            local, active, *_ = s.local_state(path)
            add, lines = [], []
            for c in row["branches"]:
                if c["action"] != "retire":
                    continue
                b, h = c["branch"], c["sha"]
                s.git(path, "check-ref-format", "refs/heads/" + b)
                if s.git(path, "rev-parse", "--verify", prefix + b).strip() != h:
                    raise s.Stop("Missing or changed recovery ref " + b)
                if (b in remote and remote[b][0] != h) or (
                    b in local and local[b] != h
                ):
                    raise s.Stop("Name reused. Refusing to overwrite " + b)
                if b in active and b not in local:
                    raise s.Stop("Branch name in use by unborn worktree " + b)
                if b not in remote:
                    add.append(c)
                if c["local"] and b not in local:
                    lines.append("create refs/heads/" + b + " " + h)
            push(path, name, add, prefix)
            after = s.branches(name)
            if any(after.get(c["branch"], (None,))[0] != c["sha"] for c in add):
                raise s.Stop("Restore verification failed")
            now_active = s.local_state(path)[1]
            if any(line.split()[1][11:] in now_active for line in lines):
                raise s.Stop("Local branch name now in use")
            transaction(path, lines)
            restored = s.local_state(path)[0]
            if any(
                restored.get(c["branch"]) != c["sha"]
                for c in row["branches"]
                if c["action"] == "retire" and c["local"]
            ):
                raise s.Stop("Local restoration could not be verified")
            print(
                name, "restored", len(add), "remote and", len(lines), "local branches"
            )
    return 0
