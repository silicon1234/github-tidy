"""GitHub data and local Git plumbing. No checkouts or shell evaluation."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import local_paths

BASE = Path.home()
HOST = "github.com"
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
ENV.pop("GH_DEBUG", None)
ENV.update(
    GIT_TERMINAL_PROMPT="0",
    GIT_OPTIONAL_LOCKS="0",
    GIT_NO_REPLACE_OBJECTS="1",
    GIT_NO_LAZY_FETCH="1",
    GH_HOST=HOST,
    GH_PROMPT_DISABLED="1",
    GH_NO_UPDATE_NOTIFIER="1",
    LC_ALL="C",
)


class Stop(RuntimeError):
    pass


def run(*args, stdin=None, timeout=180):
    # Neither stderr nor TimeoutExpired's command line belongs in a report.
    tool = args[0]
    try:
        proc = subprocess.run(
            args,
            input=stdin or "",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            env=ENV,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise Stop(
            f"{tool} timed out after {timeout}s. Verify state before retrying."
        ) from None
    if proc.returncode:
        hint = (
            "Check gh auth status and permissions."
            if tool == "gh"
            else "Check Git access and repository state."
        )
        raise Stop(f"{tool} failed (exit {proc.returncode}). {hint}")
    return proc.stdout


def git(path, *args, **kwargs):
    return run(
        "git",
        "-C",
        path,
        "-c",
        "push.followTags=false",
        "-c",
        "push.recurseSubmodules=no",
        *args,
        **kwargs,
    )


def api(endpoint, *options):
    return json.loads(run("gh", "api", "--hostname", HOST, endpoint, *options))


def pages(endpoint):
    return [row for page in api(endpoint, "--paginate", "--slurp") for row in page]


def inventory():
    login = api("user")["login"]
    repos = pages("user/repos?affiliation=owner&per_page=100")
    return login, {r["full_name"]: r for r in repos if r["owner"]["login"] == login}


def writable(r, name, login):
    return (
        r["full_name"] == name
        and r["owner"]["login"] == login
        and r["visibility"] == "private"
        and r["private"]
        and not any(r[k] for k in ("fork", "archived", "disabled", "is_template"))
        and r["permissions"]["push"]
    )


def identity(name, login):
    r = api("repos/" + name)
    if not writable(r, name, login):
        raise Stop("Repository identity, visibility or write permission changed")
    return r


def branches(name):
    rows = pages(f"repos/{name}/branches?per_page=100")
    refs = {b["name"]: (b["commit"]["sha"], b["protected"]) for b in rows}
    if len(refs) != len(rows) or any(
        not re.fullmatch("[a-f0-9]{40}", h) or type(p) is not bool
        for h, p in refs.values()
    ):
        raise Stop("Inconsistent branch inventory")
    return refs


def pulls(name):
    rows = pages(f"repos/{name}/pulls?state=open&per_page=100")
    return [
        dict(
            number=p["number"],
            title=p["title"],
            draft=p["draft"],
            head=p["head"]["ref"],
            sha=p["head"]["sha"],
            base=p["base"]["ref"],
            internal=(p["head"]["repo"] or {}).get("full_name") == name,
            labels=[item["name"] for item in p["labels"]],
        )
        for p in rows
    ]


def delivered(name):
    # A squash or rebase needs proof for this exact head and landing commit.
    owner, repo = name.split("/")
    query = """query($owner:String!,$repo:String!,$endCursor:String){
      repository(owner:$owner,name:$repo){
        pullRequests(states:MERGED,first:100,after:$endCursor){
          pageInfo{hasNextPage endCursor}
          nodes{number headRefName headRefOid headRepository{nameWithOwner}
            baseRefName mergedAt mergeCommit{oid}}
        }
      }
    }"""
    results = api(
        "graphql",
        "--paginate",
        "--slurp",
        "-f",
        "query=" + query,
        "-f",
        "owner=" + owner,
        "-f",
        "repo=" + repo,
    )
    found = {}
    for page in results:
        for row in page["data"]["repository"]["pullRequests"]["nodes"]:
            if (row["headRepository"] or {}).get("nameWithOwner") == name and row[
                "mergeCommit"
            ]:
                found[(row["headRefName"], row["headRefOid"])] = (
                    row["baseRefName"],
                    row["mergeCommit"]["oid"],
                    row["mergedAt"],
                    row["number"],
                )
    return found


def report_parent():
    if sys.platform == "darwin":
        return BASE / "Library/Application Support/GitHub Tidy"
    return (
        local_paths.directory(
            os.environ.get("XDG_STATE_HOME") or BASE / ".local/state", absolute=True
        )
        / "github-tidy"
    )


def config():
    base = local_paths.directory(
        os.environ.get("XDG_CONFIG_HOME") or BASE / ".config", absolute=True
    )
    path = base / "github-tidy/config.json"
    if path.parent.is_symlink() or path.is_symlink():
        raise Stop(
            "Use a regular configuration file outside symlinked settings folders"
        )
    if not path.exists():
        return {}
    info = path.stat()
    if not path.is_file() or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise Stop("Use an owned configuration file without shared write access")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) - {"checkouts", "exclude", "keep"}:
        raise Stop("Expected checkouts, exclude or keep in " + str(path))
    for key, values in data.items():
        if not isinstance(values, list) or not all(
            isinstance(v, str) and v.strip() for v in values
        ):
            raise Stop(key + " must be a list of nonempty strings")
    if any(not Path(x).expanduser().is_absolute() for x in data.get("checkouts", [])):
        raise Stop("Use absolute checkout paths or ~/ in " + str(path))
    return data


def repo_name(url):
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?",
        url,
    )
    return match[1] if match else None


def discover(extra):
    # Never scan a home directory. No settings are loaded from a repository.
    paths = [
        local_paths.directory(v, absolute=True) for v in config().get("checkouts", [])
    ]
    explicit = [local_paths.directory(v) for v in extra]
    if not paths and not explicit:
        here = Path.cwd()
        checkout = next(
            (p for p in [here, *here.parents] if (p / ".git").exists()), None
        )
        if checkout:
            paths.append(checkout)
    found = {}
    for path in paths + explicit:
        if not (path / ".git").exists():
            raise Stop("Checkout not found " + str(path))
        names = set()
        for remote in git(path, "remote").splitlines():
            name = repo_name(git(path, "remote", "get-url", remote).strip())
            if not name:
                continue
            names.add(name)
            if name in found and found[name] != path.resolve():

                def common(root):
                    return Path(
                        git(
                            root,
                            "rev-parse",
                            "--path-format=absolute",
                            "--git-common-dir",
                        ).strip()
                    ).resolve()

                if common(found[name]) != common(path):
                    raise Stop("Multiple independent checkouts for " + name)
            found[name] = path.resolve()
        if not names:
            raise Stop("No GitHub.com remote in " + str(path))
    if not found:
        raise Stop("Run in a GitHub checkout, pass --checkout PATH, or try --demo")
    return found


def remote_url(name):
    return "https://github.com/" + name + ".git"


def ensure_remote(path, name):
    url = remote_url(name)
    if (
        git(path, "ls-remote", "--get-url", url).strip() != url
        or git(path, "config", "--list", "--name-only").lower().find(".pushinsteadof")
        >= 0
    ):
        raise Stop("Unexpected Git URL rewrite")
    urls = [
        git(path, "remote", "get-url", r).strip()
        for r in git(path, "remote").splitlines()
    ]
    if name not in {repo_name(u) for u in urls}:
        raise Stop("Local repository mapping changed")


def objects(path, refs, name, temp):
    """Use an isolated object store for missing heads. Never update tracking refs."""
    if git(path, "rev-parse", "--is-shallow-repository").strip() != "false":
        raise Stop("Full history required")
    if Path(
        git(
            path, "rev-parse", "--path-format=absolute", "--git-path", "info/grafts"
        ).strip()
    ).exists():
        raise Stop("Local grafts would distort ancestry")
    folder = git(
        path, "rev-parse", "--path-format=absolute", "--git-path", "objects"
    ).strip()
    git(temp, "init", "--bare", "--template=", "-q")
    (Path(temp) / "objects/info/alternates").write_text(folder + "\n")
    shas = {x[0] for x in refs.values()}

    def missing():
        data = git(
            temp,
            "cat-file",
            "--batch-check=%(objectname) %(objecttype)",
            stdin="".join(s + "\n" for s in shas),
        )
        return shas - {
            item.split()[0] for item in data.splitlines() if item.endswith(" commit")
        }

    need = missing()
    if need:
        # Give Git negotiation tips to avoid re-downloading a large repository.
        tips = git(
            path, "for-each-ref", "--format=%(objectname)", "refs/heads", "refs/remotes"
        ).splitlines()
        if tips:
            git(
                temp,
                "update-ref",
                "--stdin",
                stdin="".join(
                    f"create refs/cache/{i} {s}\n" for i, s in enumerate(set(tips))
                ),
            )
        git(
            temp,
            "fetch",
            "-q",
            "--no-tags",
            "--no-write-fetch-head",
            remote_url(name),
            *["refs/heads/" + b for b, (h, _) in refs.items() if h in need],
            timeout=480,
        )
        if missing():
            raise Stop("Branch moved or Git objects missing during fetch")
    return temp


def local_state(path, include_local=False):
    local = {}
    data = git(
        path,
        "for-each-ref",
        "--format=%(refname:strip=2)%09%(objectname)%09%(upstream:remoteref)%09%(upstream:remotename)%09%(symref)",
        "refs/heads",
    )
    tracked = set()
    for line in data.splitlines():
        b, h, up, remote, sym = line.split("\t")
        local[b] = h
        if up.startswith("refs/heads/"):
            upstream = up[11:]
            if not include_local or upstream != b or remote == ".":
                tracked.add(upstream)
        if sym:
            tracked.add(b)
    active, tips, trees = set(), set(), []
    for field in git(path, "worktree", "list", "--porcelain", "-z").split("\0"):
        if field.startswith("worktree "):
            trees.append(field[9:])
        if field.startswith("branch refs/heads/"):
            active.add(field[18:])
        if field.startswith("HEAD "):
            tips.add(field[5:])
    return local, active, tracked, tips, trees


def live_tip(name, branch):
    return api("repos/" + name + "/branches/" + quote(branch, safe=""))["commit"]["sha"]


def activity(name, refs):
    # GitHub's event feed is bounded. Presence can veto retirement, absence
    # is never evidence that a branch has been abandoned.
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    recent = set()
    for event in pages("repos/" + name + "/events?per_page=100"):
        if event.get("type") not in ("CreateEvent", "PushEvent"):
            continue
        stamp = datetime.fromisoformat(event["created_at"].replace("Z", "+00:00"))
        if (now - stamp).total_seconds() < 14 * 86400:
            branch = (event["payload"].get("ref") or "").removeprefix("refs/heads/")
            if branch in refs:
                recent.add(branch)
    mentioned = set()
    for pull in pages("repos/" + name + "/pulls?state=open&per_page=100"):
        body = pull.get("body") or ""
        mentioned.update(b for b in refs if b in body)
    return recent, mentioned
