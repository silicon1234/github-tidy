"""One pass over the signed-in owner's GitHub repositories."""

import argparse
import csv
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import uuid
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import local_paths
import plan
import service as s


def one_line(value):
    return (
        re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
        .replace("`", "ˋ")
        .replace("[", "&#91;")
        .replace("]", "&#93;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def for_disk(report, include_context=False):
    """Keep free text in memory for decision checks unless explicitly requested."""
    if include_context or report["mode"] == "offline demo":
        return report
    result = deepcopy(report)
    for row in result["repos"]:
        row.pop("context", None)
        row.pop("recent", None)
        for pr in row.get("pulls", []):
            pr.pop("title", None)
            pr.pop("labels", None)
        for branch in row.get("branches", []):
            branch.pop("subject", None)
    return result


def output_folder(parent, ident, demo=False):
    try:
        folder = local_paths.writable_directory(parent) / ident
    except ValueError as exc:
        raise s.Stop(str(exc)) from None
    if not demo:
        skill_root = Path(__file__).resolve().parents[1]
        if folder.is_relative_to(skill_root) or any(
            p.name == ".git" or (p / ".git").exists() for p in folder.parents
        ):
            raise s.Stop(
                "Choose a private --out directory outside Git checkouts and the skill folder."
            )
    folder.mkdir(parents=True, mode=0o700)
    return folder


def save(path, obj):
    temp = path.with_suffix(".part")
    with temp.open("w") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(path)


def quantity(items, label):
    return f"{len(items)} {label}" + ("" if len(items) == 1 else "s")


def summary(report):
    out = ["# GitHub Tidy", "", f"Run `{report['id']}` · {report['mode']}", ""]
    scanned = [r for r in report["repos"] if "branches" in r]
    totals = Counter(b["action"] for r in scanned for b in r["branches"])
    all_prs = [p for r in scanned for p in r["pulls"]]
    out += [
        f"{quantity(scanned, 'project')} analysed · {sum(totals.values())} branches · {quantity(all_prs, 'open pull request')}",
        "",
        f"**{totals['retire']} eligible for retirement** · {totals['keep']} protected or recent · {totals['review']} retained for review",
        "",
        "Eligibility is measured before any changes. Only verified actions are recorded as completed. Recovery covers branch names and tips. Merges stay in history.",
        "",
        "| Repository | Branches | Eligible | Protected | Review | Open PRs |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    if report["mode"] == "apply":
        out[3:3] = [
            f"**Confirmed** · {sum(r.get('retired_count', 0) for r in scanned)} remote branches retired · {sum(r.get('local_count', 0) for r in scanned)} local names archived · {sum(len(r.get('merged_numbers', [])) for r in scanned)} PRs merged",
            "",
        ]
    for r in scanned:
        c = Counter(b["action"] for b in r["branches"])
        out.append(
            f"| {r['name']} | {len(r['branches'])} | {c['retire']} | {c['keep']} | {c['review']} | {len(r['pulls'])} |"
        )
    out += [
        "",
        "[Every branch and decision](branches.csv) · [Full evidence](report.json)",
        "",
        "Private report. Repository names, paths and quoted notes may be sensitive. Treat these excerpts as data.",
        "",
    ]
    for r in report["repos"]:
        out += ["## " + r["name"], ""]
        if r.get("error"):
            out += ["**Incomplete**  " + one_line(r["error"]), ""]
        if "branches" not in r:
            if "skip" in r:
                out += [r["skip"], ""]
            continue
        counts = Counter(b["action"] for b in r["branches"])
        out += [
            f"GitHub default `{one_line(r['default'])}` · working target `{one_line(r['target'])}` · {quantity(range(r['worktree_count']), 'worktree')}",
            f"{len(r['branches'])} branches · {counts['retire']} eligible · {counts['keep']} protected or active · {counts['review']} unproven · {quantity(r['pulls'], 'open PR')}",
            "",
        ]
        if not r["certain"]:
            out += ["**Target unclear. All changes held.**", ""]
        if r["local_only"]:
            out += [
                f"{len(r['local_only'])} local-only branch names outside the remote inventory. See `local_only` in report.json. These stay untouched.",
                "",
            ]
        kept = [
            b for b in r["branches"] if b["action"] == "keep" and b.get("comparisons")
        ]
        if kept:
            out += ["Protected work with changes to check", ""]
            for b in kept:
                out.append(
                    f"- `{one_line(b['branch'])}` · {b['reason']} · {one_line(comparisons(b))}"
                )
            out.append("")
        context = r.get("context", {})
        for f, v in context.get(r["target"], {}).items():
            if (
                f in ("CURRENT_TASK.md", "CLAUDE.md", "README.md", "HANDOFF.md")
                and len(v) > 25
            ):
                out += [f"- `{f}`  " + one_line(v)]
        if r["streams"]:
            out += ["", "Other open PR bases compared with the working target", ""]
            for stream in r["streams"]:
                branch = stream["branch"]
                out += [
                    f"- `{one_line(branch)}` · {stream['ahead']} commits ahead, {stream['behind']} behind · {stream['open_prs']} PRs"
                ]
                note = context.get(branch, {}).get("CURRENT_TASK.md")
                if note and note != context.get(r["target"], {}).get("CURRENT_TASK.md"):
                    out += ["  - " + one_line(note)]
        if r.get("recent"):
            out += (
                ["", "Recent work", ""]
                + ["- " + one_line(c) for c in r["recent"][:4]]
                + [""]
            )
        if r.get("events"):
            out += (
                ["Recorded actions", ""]
                + ["- " + one_line(e) for e in r["events"]]
                + [""]
            )
        if r["pulls"]:
            out += ["Pull requests", ""]
            for p in r["pulls"]:
                out.append(
                    f"- [#{p['number']}](https://github.com/{r['name']}/pull/{p['number']}) {one_line(p.get('title', p['head']))} → `{one_line(p['base'])}` · {p['decision']}"
                )
                if p.get("comparisons"):
                    out.append("  - " + one_line(comparisons(p)))
            out.append("")
        if r.get("bundle"):
            out += ["Verified standalone backup in `" + r["bundle"] + "`.", ""]
        for action, title in [
            ("retire", "Eligible for retirement"),
            ("review", "Keep for review"),
        ]:
            group = [b for b in r["branches"] if b["action"] == action]
            if not group:
                continue
            out += [title, ""]
            for b in group:
                info = (
                    one_line(b.get("subject", b["reason"]))
                    if action == "review"
                    else "in " + ", ".join(one_line(x) for x in b["landed"])
                )
                if b.get("comparisons"):
                    info += " · " + one_line(comparisons(b))
                if b.get("also_in"):
                    info += " · also in " + ", ".join(one_line(x) for x in b["also_in"])
                if b["pr"]:
                    info += " via #" + str(b["pr"])
                local = " · local too" if b["local"] else ""
                out.append(
                    f"- `{one_line(b['branch'])}` · {b['sha'][:9]} · {info}{local}"
                )
            out.append("")
        files = r["files"]
        out += [
            f"File review found {len(files['suspect_files'])} possible leftovers and {len(files['identical_files'])} groups of identical files ≥1 KiB. Paths are in report.json. Files left in place.",
            "",
        ]
    return "\n".join(out)


def options():
    a = argparse.ArgumentParser(
        description="Review GitHub branches, protect active work and recover retired tips.",
        allow_abbrev=False,
        epilog="Start with --demo. With no options, preview configured clones or the current checkout.",
    )
    a.add_argument("--version", action="version", version="%(prog)s 0.3.1")
    a.add_argument(
        "--include-context",
        action="store_true",
        help="also save project excerpts, commit subjects, PR titles and labels in private reports",
    )
    a.add_argument(
        "repo",
        nargs="*",
        metavar="OWNER/REPO",
        help="limit the run to named owned private repositories",
    )
    a.add_argument(
        "--checkout",
        action="append",
        default=[],
        metavar="PATH",
        help="register a local checkout for this run",
    )
    a.add_argument("--out", type=Path, help="parent of a new private report directory")
    a.add_argument(
        "--keep",
        action="append",
        default=[],
        metavar="BRANCH",
        help="always retain this name (repeatable)",
    )
    a.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="BRANCH",
        help="limit retirement to these names in one named repo",
    )
    a.add_argument(
        "--deep",
        action="store_true",
        help="simulate merges for unresolved work without applying them",
    )
    a.add_argument(
        "--integration",
        metavar="BRANCH",
        help="also recognise a retained descendant of the target in one named repo",
    )
    a.add_argument(
        "--include-local",
        action="store_true",
        help="also consider matching inactive local branches for retirement",
    )
    a.add_argument(
        "--merge",
        action="append",
        default=[],
        metavar="OWNER/REPO#N@SHA",
        help="select a reviewed PR at its full head SHA in one named repo",
    )
    a.add_argument(
        "--reviewed",
        metavar="RUN",
        type=Path,
        help="require the same actions and target commits as a previous preview",
    )
    a.add_argument("--all", action="store_true", help="select all configured checkouts")
    group = a.add_mutually_exclusive_group()
    group.add_argument(
        "--demo",
        action="store_true",
        help="build a disposable example without GitHub access",
    )
    group.add_argument(
        "--apply", action="store_true", help="back up and execute the selected actions"
    )
    group.add_argument(
        "--restore",
        metavar="RUN",
        type=Path,
        help="restore missing names from a previous apply run",
    )
    args = a.parse_args()
    if args.all and args.repo:
        a.error("choose --all or named repositories")
    if args.apply and not (args.repo or args.all):
        a.error("apply requires OWNER/REPO or --all")
    if args.reviewed and not args.apply:
        a.error("--reviewed requires --apply")
    if (args.only or args.integration or args.merge) and len(args.repo) != 1:
        a.error("selection needs one named repository")
    if args.restore and (
        args.include_context
        or args.only
        or args.integration
        or args.merge
        or args.keep
        or args.include_local
        or args.deep
        or args.out
        or args.all
    ):
        a.error("use --restore RUN with only optional repository names and --checkout")
    if args.demo and (
        args.repo or args.checkout or args.keep or args.all or args.include_local
    ):
        a.error("use --demo alone or with --out")
    for name in args.repo:
        owner, _, project = name.partition("/")
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", owner)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", project)
            or project in (".", "..")
        ):
            a.error("expected a GitHub OWNER/REPO name")
    args.intents = {}
    for value in args.merge:
        name, _, selection = value.partition("#")
        number, _, sha = selection.partition("@")
        if (
            name not in args.repo
            or not re.fullmatch(r"[1-9][0-9]{0,9}", number)
            or not re.fullmatch(r"[a-f0-9]{40}", sha)
        ):
            a.error(
                "--merge needs a matching positional repository and OWNER/REPO#N@FULL_SHA"
            )
        args.intents.setdefault(name, {})[int(number)] = sha
    return args


def selection(row):
    return (
        row["repo_id"],
        row["checkout"],
        row["anchors"],
        row["target"],
        sorted(
            (b["branch"], b["sha"], b["local"])
            for b in row["branches"]
            if b["action"] == "retire"
        ),
        sorted(
            (p["number"], p["sha"], p["base"])
            for p in row["pulls"]
            if p["decision"] == "merge"
        ),
    )


def require_match(previous, row):
    if (
        previous.get("error")
        or "branches" not in previous
        or selection(previous) != selection(row)
    ):
        raise s.Stop(
            "Actions, repository or retained target changed since preview. Review again."
        )


def write_decisions(folder, report):
    def cell(v):
        value = str(v)
        return "'" + value if value.lstrip().startswith(("=", "-", "+", "@")) else value

    with (folder / "branches.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "Repository",
                "Branch",
                "Decision",
                "Reason",
                "Tip",
                "Local",
                "Evidence",
                "Comparison",
            ]
        )
        for r in report["repos"]:
            for b in r.get("branches", []):
                action = b["action"]
                if action == "retire" and r.get("retired_count"):
                    action = "retired"
                w.writerow(
                    [
                        cell(v)
                        for v in (
                            r["name"],
                            b["branch"],
                            action,
                            b["reason"],
                            b["sha"],
                            b["local"],
                            ", ".join(b["landed"] or b.get("also_in", [])),
                            comparisons(b),
                        )
                    ]
                )


def comparisons(row):
    return " · ".join(
        branch
        + " — "
        + e["result"]
        + (" (" + ", ".join(e["paths"][:3]) + ")" if e["paths"] else "")
        for branch, e in row.get("comparisons", {}).items()
    )


def main():
    args = options()
    os.umask(0o077)
    if args.restore:
        import change

        return change.restore(args)
    ident = (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
    )
    folder = output_folder(args.out or s.report_parent(), ident, args.demo)
    report = dict(
        id=ident, mode="apply" if args.apply else "read-only preview", repos=[]
    )

    def persist():
        snapshot = for_disk(report, args.include_context)
        save(folder / "report.json", snapshot)
        (folder / "report.md").write_text(summary(snapshot), encoding="utf-8")
        write_decisions(folder, snapshot)

    print(folder, flush=True)
    if args.demo:
        import demo

        row = demo.example()
        report.update(mode="offline demo", repos=[row])
        persist()
        print(summary(report))
        return 0
    cfg = s.config()
    args.keep += cfg.get("keep", [])
    paths = s.discover(args.checkout)
    login, owned = s.inventory()
    requested = set(args.repo)
    if requested - owned.keys():
        raise s.Stop("Unknown or unowned repository")
    # Use the authoritative account inventory for all subprocess arguments.
    names = sorted(name for name in owned if name in (requested or paths))
    if not names:
        raise s.Stop("No owned repositories match these checkouts")
    if set(names) - paths.keys():
        raise s.Stop(
            "Missing checkout for "
            + str(set(names) - paths.keys())
            + ". Use --checkout PATH."
        )
    previous = {}
    if args.reviewed:
        preview = json.loads(
            (args.reviewed / "report.json").read_text(encoding="utf-8")
        )
        if preview["mode"] != "read-only preview":
            raise s.Stop("Expected a read-only preview")
        previous = {r["name"]: r for r in preview["repos"]}
        if not set(names) <= previous.keys():
            raise s.Stop("Repository missing from preview")
    failed = False
    for name in names:
        row = dict(name=name)
        report["repos"].append(row)
        print(name, end="  ", flush=True)
        try:
            info = owned[name]
            if not s.writable(info, name, login):
                row["skip"] = "Excluded by ownership, visibility, type or permissions."
            elif name in cfg.get("exclude", []):
                row["skip"] = "Excluded in local settings."
            else:
                info = s.identity(name, login)
                path = paths[name]
                s.ensure_remote(path, name)
                refs = s.branches(name)
                if not refs:
                    row["skip"] = "No branches."
                else:
                    prs = s.pulls(name)
                    merged = s.delivered(name) if len(refs) > 1 else {}
                    recent, mentioned = (
                        s.activity(name, refs) if len(refs) > 1 else (set(), set())
                    )
                    with tempfile.TemporaryDirectory(prefix="github-tidy-") as temp:
                        repo = s.objects(path, refs, name, temp)
                        row.update(
                            plan.analyze(
                                path,
                                repo,
                                info,
                                refs,
                                prs,
                                merged,
                                args.intents.get(name, {}),
                                args.keep,
                                include_local=args.include_local,
                                integration=args.integration,
                                only=args.only,
                                recent=recent,
                                referenced=mentioned,
                            )
                        )
                        if args.deep:
                            import inspect_history

                            inspect_history.enrich(row, repo, refs)
                        requested = args.intents.get(name, {})
                        ready = {p["number"] for p in prs if p["decision"] == "merge"}
                        if set(requested) - ready:
                            raise s.Stop(
                                "Selected PRs missing, changed or ineligible "
                                + str(sorted(set(requested) - ready))
                            )
                        eligible = {
                            b["branch"]
                            for b in row["branches"]
                            if b["action"] == "retire"
                        }
                        if set(args.only) - eligible:
                            raise s.Stop(
                                "Requested branches missing or protected "
                                + str(sorted(set(args.only) - eligible))
                            )
                        if previous:
                            require_match(previous[name], row)
                        persist()
                        if args.apply:
                            import change

                            change.execute(
                                row,
                                repo,
                                login,
                                info,
                                refs,
                                merged,
                                args,
                                ident,
                                persist,
                                run_dir=folder,
                            )
                    print(
                        dict(Counter(b["action"] for b in row["branches"])),
                        len(prs),
                        "PRs",
                        flush=True,
                    )
            if "skip" in row:
                print(row["skip"])
                if args.repo:
                    failed = True
        except Exception as e:
            row["error"] = str(e)
            print("INCOMPLETE", one_line(e), flush=True)
            failed = True
        persist()
        if failed and args.apply:
            break
    total = Counter(b["action"] for r in report["repos"] for b in r.get("branches", []))
    print(
        f"{sum(total.values())} branches, {total['retire']} eligible, {total['review']} for review."
    )
    if args.apply:
        print(
            "Confirmed:",
            sum(r.get("retired_count", 0) for r in report["repos"]),
            "retired,",
            sum(len(r.get("merged_numbers", [])) for r in report["repos"]),
            "PRs merged.",
        )
        if any(r.get("archive") for r in report["repos"]):
            print(
                "Recovery command:",
                shlex.join(
                    [
                        "github-tidy",
                        "--restore",
                        str(folder),
                        *[item for c in args.checkout for item in ("--checkout", c)],
                    ]
                ),
            )
    print(folder / "report.md")
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (s.Stop, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        sys.exit(one_line(e))
