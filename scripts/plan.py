"""Build the project brief and classify work from a single snapshot."""

import json
import re
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import service as s

DOCS = (
    "CLAUDE.md",
    "AGENTS.md",
    "CURRENT_TASK.md",
    "HANDOFF.md",
    "RULES.md",
    "README.md",
)
LIVE = re.compile(
    r'\b(?:live|integration|primary|working) branch(?: is\s+|\s*[:=]\s*|\s+(?=[`"\']))[`"\']?([\w./-]+)',
    re.I,
)
RESERVED = re.compile(
    r"^(?:main|master|prod(?:uction)?|staging|develop(?:ment)?|dev|trunk|gh-pages|release[s]?|hotfix|deploy|archive|keep|backup|autosync|stable|support|v\d+)(?:$|[-/._])",
    re.I,
)
HOLD = re.compile(
    r"\b(?:wip|hold|blocked|paused|wait|frozen|experimental|draft|d[nm]m|do[ -]not[ -]merge|don.t merge|do[ -]not[ -]delete|keep)\b",
    re.I,
)


def docs(repo, sha):
    result = {}
    for row in s.git(repo, "ls-tree", "-l", sha, "--", *DOCS).splitlines():
        mode, kind, oid, size, file = row.split()
        if mode.startswith("100") and kind == "blob" and int(size) < 2_000_000:
            result[file] = s.git(repo, "cat-file", "blob", oid)[:24000]
    return result


def signals(repo, refs, default):
    evidence = {default: docs(repo, refs[default][0])}

    def named(d):
        return {
            b.rstrip(".")
            for text in d.values()
            for b in LIVE.findall(text.replace("*", ""))
        }

    choices = named(evidence[default])
    targets = [default]
    if len(choices) == 1:
        target = next(iter(choices))
        if target in refs and target != default:
            evidence[target] = docs(repo, refs[target][0])
            if not named(evidence[target]) - {target}:
                targets.append(target)
    certain = not choices or choices == {targets[-1]}
    return targets, certain, evidence


def outline(text):
    lines = [item.strip() for item in text.splitlines() if item.strip()]
    return " ".join(lines[:5])[:450]


def file_review(repo, sha):
    groups = defaultdict(list)
    leftovers, folders = [], Counter()
    for row in s.git(repo, "ls-tree", "-rlz", sha).split("\0"):
        if not row:
            continue
        head, file = row.split("\t", 1)
        mode, kind, h, size = head.split()
        if kind != "blob" or not mode.startswith("100"):
            continue
        folders[file.split("/")[0] if "/" in file else "(root)"] += 1
        if re.search(
            r"(?i)(?:^|/)(?:\.ds_store|thumbs\.db|.*\.(?:orig|rej|bak|tmp|pyc|swp)|.* copy\.\w+)$",
            file,
        ):
            leftovers.append(file)
        if int(size) >= 1024:
            groups[(h, int(size))].append(file)
    copies = sorted(
        [dict(paths=v, bytes_each=n) for (_, n), v in groups.items() if len(v) > 1],
        key=lambda g: g["bytes_each"] * (len(g["paths"]) - 1),
        reverse=True,
    )
    return dict(
        suspect_files=leftovers,
        identical_files=copies,
        top_folders=folders.most_common(10),
    )


def merge_reason(pr, target, certain, local, active, pulls, refs, settings, intent):
    b = pr["head"]
    if pr["draft"]:
        return "draft"
    if not certain or pr["base"] != target:
        return "different base or unclear live branch"
    if not pr["internal"] or refs.get(b) != (pr["sha"], False):
        return "external, protected or changed head"
    if (
        b in active
        or (b in local and local[b] != pr["sha"])
        or RESERVED.search(b)
        or any(p["base"] == b for p in pulls)
    ):
        return "working branch or PR dependency"
    if HOLD.search(" ".join([pr["title"], b, *pr["labels"]]).replace("_", " ")):
        return "hold or work in progress"
    if settings["delete_branch_on_merge"] or not settings["allow_merge_commit"]:
        return "repository merge policy"
    if intent != pr["sha"]:
        return "requires explicit selection"
    return ""


def ready(name, pr, base_sha):
    # No admin bypass, no absent/partial CI, no pending review.
    fields = "state,isDraft,headRefOid,headRefName,baseRefName,baseRefOid,reviewDecision,mergeStateStatus,mergeable,statusCheckRollup,isCrossRepository,labels,title"
    d = json.loads(
        s.run("gh", "pr", "view", str(pr["number"]), "--repo", name, "--json", fields)
    )
    labels = [x["name"] for x in d["labels"]]
    if not (
        d["state"] == "OPEN"
        and d["isDraft"] is False
        and not d["isCrossRepository"]
        and d["headRefName"] == pr["head"]
        and d["headRefOid"] == pr["sha"]
        and d["baseRefName"] == pr["base"]
        and d["baseRefOid"] == base_sha
        and d["reviewDecision"] == "APPROVED"
        and d["mergeStateStatus"] == "CLEAN"
        and d["mergeable"] == "MERGEABLE"
        and d["title"] == pr["title"]
        and sorted(labels) == sorted(pr["labels"])
    ):
        return False
    checks = d["statusCheckRollup"]
    return bool(checks) and all(
        (
            c.get("__typename") == "CheckRun"
            and c.get("status") == "COMPLETED"
            and c.get("conclusion") == "SUCCESS"
        )
        or (c.get("__typename") == "StatusContext" and c.get("state") == "SUCCESS")
        for c in checks
    )


def analyze(
    path,
    repo,
    settings,
    refs,
    pulls,
    merged,
    intents,
    keep,
    *,
    include_local=False,
    integration=None,
    only=(),
    recent=(),
    referenced=(),
):
    name, default = settings["full_name"], settings["default_branch"]
    local, active, tracked, tips, trees = s.local_state(
        path, include_local=include_local
    )
    targets, certain, evidence = signals(repo, refs, default)
    target = targets[-1]
    base = refs[target][0]
    if integration:
        if integration not in refs:
            raise s.Stop("Requested integration branch is missing")
        # An extra retention target never changes a PR's destination.
        if (
            s.git(
                repo, "rev-list", "--count", refs[integration][0] + ".." + base
            ).strip()
            != "0"
        ):
            raise s.Stop("Integration branch must contain the documented target")
        if integration not in targets:
            targets.append(integration)
        evidence[integration] = docs(repo, refs[integration][0])
    anchors = {
        b: set(s.git(repo, "rev-list", refs[b][0]).splitlines()) for b in targets
    }
    # A downstream PR base can have newer work than the project's stated live branch.
    # Surface and protect it, without using it to justify retiring other branches.
    streams = []
    for branch, count in Counter(p["base"] for p in pulls).most_common():
        if branch in targets or branch not in refs:
            continue
        oid = refs[branch][0]
        behind, ahead = map(
            int,
            s.git(
                repo, "rev-list", "--left-right", "--count", base + "..." + oid
            ).split(),
        )
        streams.append(
            dict(branch=branch, head=oid, ahead=ahead, behind=behind, open_prs=count)
        )
        if ahead:
            evidence[branch] = docs(repo, oid)
    all_docs = "\n".join(body for d in evidence.values() for body in d.values())
    # Include local edits to instructions in every worktree as retention signals only.
    for wt in trees:
        for doc in DOCS:
            f = Path(wt) / doc
            if f.is_file() and not f.is_symlink():
                with f.open(errors="replace") as src:
                    all_docs += "\n" + src.read(24000)
    for p in pulls:
        reason = merge_reason(
            p,
            target,
            certain,
            local,
            active,
            pulls,
            refs,
            settings,
            intents.get(p["number"]),
        )
        if not reason and (
            p["head"] in keep
            or p["head"] in targets
            or p["sha"] in tips
            or p["head"] in all_docs
        ):
            reason = "retained by project or worktree"
        if p["sha"] in anchors[target] and not p["draft"] and p["base"] == target:
            reason = "head already in target"
        if not reason and not ready(name, p, base):
            reason = "review, mergeability or CI unconfirmed"
        p["decision"] = reason or "merge"
    connected = {p[k] for p in pulls for k in ("base", "head")}
    connected_tips = {p["sha"] for p in pulls}
    other_tips = {
        stream["branch"]: set(
            s.git(repo, "rev-list", stream["head"], "^" + base).splitlines()
        )
        for stream in streams
        if stream["ahead"]
    }
    data = s.git(
        repo,
        "log",
        "--no-walk=unsorted",
        "--format=%H%x09%ct%x09%s",
        "--stdin",
        stdin="".join(h + "\n" for h in {v[0] for v in refs.values()}),
    )
    messages = {
        k: (int(t), msg)
        for k, t, msg in (row.split("\t", 2) for row in data.splitlines())
    }
    now = time.time()
    rows = []
    for b, (h, protected) in sorted(refs.items()):
        timestamp, subject = messages[h]
        age = (now - timestamp) / 86400
        landed = [t for t, commits in anchors.items() if h in commits]
        proof = merged.get((b, h))
        if proof:
            _, commit, when, _ = proof
            matches = [t for t, commits in anchors.items() if commit in commits]
            if matches:
                age = min(
                    age,
                    (
                        now
                        - datetime.fromisoformat(
                            when.replace("Z", "+00:00")
                        ).timestamp()
                    )
                    / 86400,
                )
                landed = list(dict.fromkeys(landed + matches))
            else:
                proof = None
        r = dict(
            branch=b,
            sha=h,
            local=b in local,
            landed=landed,
            subject=subject[:180],
            age_days=int(age),
            pr=proof[3] if proof else None,
            action="keep",
        )
        if b in targets or RESERVED.search(b) or protected:
            why = "protected or central"
        elif b in keep:
            why = "explicitly retained"
        elif b in referenced:
            why = "referenced by an open PR"
        elif b in recent:
            why = "recent GitHub push or creation"
        elif b in connected or h in connected_tips:
            why = "open PR head, base or matching tip"
        elif b in active or h in tips:
            why = "checked out or matches a worktree tip"
        elif b in local and local[b] != h:
            why = "local branch differs"
        elif b in local and not include_local:
            why = "local branch retained by default"
        elif b in tracked:
            why = "upstream dependency"
        elif b in all_docs or HOLD.search(b.replace("_", " ")):
            why = "mentioned in project notes or reserved for later"
        elif not landed:
            why = "unique history or delivery unproven"
            r["action"] = "review"
            r["also_in"] = [b for b, commits in other_tips.items() if h in commits]
            if r["also_in"]:
                why = "contained in a secondary workstream only"
            else:
                # Surface the actual paths in the tip, without checking it out.
                r["tip_paths"] = s.git(
                    repo,
                    "diff-tree",
                    "--root",
                    "--no-commit-id",
                    "--name-only",
                    "--no-renames",
                    "-r",
                    "-z",
                    h,
                ).split("\0")[:-1][:20]
        elif not certain:
            why = "ambiguous project instructions"
        elif not proof and b not in local:
            why = "remote branch age unconfirmed"
        elif age < (3 if proof else 14):
            why = "recent work"
        elif (
            b in local
            and s.git(
                path,
                "reflog",
                "show",
                "-1",
                "--since=14.days.ago",
                "--format=%H",
                "refs/heads/" + b,
            ).strip()
        ):
            why = "recent local branch activity"
        elif (only and b not in only) or (intents and not only):
            why = "outside selected scope"
        else:
            r["action"] = "retire"
            why = "exact merged PR" if proof else "ancestor of retained branch"
        r["reason"] = why
        rows.append(r)
    recent = s.git(
        repo,
        "log",
        "-6",
        "--format=%cs %s",
        "--no-merges",
        "--invert-grep",
        "--grep=^autosync:",
        base,
    )
    return dict(
        name=name,
        repo_id=settings["id"],
        checkout=str(path),
        default=default,
        target=target,
        certain=certain,
        streams=streams,
        anchors={b: refs[b][0] for b in targets},
        worktrees=sorted(active),
        worktree_count=len(trees),
        local_only=sorted(set(local) - set(refs)),
        recent=recent.splitlines(),
        context={b: {f: outline(t) for f, t in d.items()} for b, d in evidence.items()},
        files=file_review(repo, base),
        branches=rows,
        pulls=pulls,
    )
