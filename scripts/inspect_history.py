"""Non-destructive comparisons. The merge engine runs in a disposable object store."""

import subprocess

import service as s


def compare(repo, target, head):
    # A simulated merge cannot prove intent or justify deleting a unique commit.
    result = subprocess.run(
        ["git", "-C", repo, "merge-tree", "--write-tree", "--name-only", target, head],
        env=s.ENV,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    lines = result.stdout.splitlines()
    if result.returncode not in (0, 1) or not lines:
        return dict(result="unavailable", paths=[])
    if result.returncode == 1:
        paths = lines[1:]
        return dict(
            result="conflict",
            paths=paths[: paths.index("") if "" in paths else 10][:10],
        )
    tree = lines[0]
    paths = s.git(
        repo,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--name-only",
        "-z",
        target,
        tree,
    ).split("\0")[:-1]
    return dict(
        result="changes" if paths else "no net change",
        count=len(paths),
        paths=paths[:10],
    )


def enrich(row, repo, refs):
    target = row["target"]
    # Check the actual PR base as well as a newer descendant of the declared target.
    joined = [v["branch"] for v in row["streams"] if not v["behind"] and v["ahead"]]
    joined += [b for b in row["anchors"] if b not in (target, row["default"])]
    candidates = [target, *joined]
    pr_heads = {p["head"] for p in row["pulls"] if p["internal"]}
    cache = {}

    def evidence(branch, sha):
        key = (branch, sha)
        if key not in cache:
            try:
                cache[key] = compare(repo, refs[branch][0], sha)
            except (s.Stop, subprocess.TimeoutExpired):
                cache[key] = dict(result="unavailable", paths=[])
        return cache[key]

    for b in row["branches"]:
        # A local name can protect unique work even without an open PR.
        # Show its contribution without changing the retention decision.
        if b["action"] == "review" or (
            b["local"] and not b["landed"] and b["branch"] not in pr_heads
        ):
            b["comparisons"] = {
                dest: evidence(dest, b["sha"])
                for dest in candidates
                if dest != b["branch"]
            }
    for p in row["pulls"]:
        if (
            p["internal"]
            and not p["draft"]
            and refs.get(p["head"], (None,))[0] == p["sha"]
        ):
            p["comparisons"] = {
                dest: evidence(dest, p["sha"])
                for dest in dict.fromkeys([p["base"], *joined])
                if dest in refs and dest != p["head"]
            }
