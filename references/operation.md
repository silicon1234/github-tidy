# Operation and recovery

## Scope

Run from a trusted full clone on macOS or Linux with Python 3.10+, Git 2.43+ and a signed-in GitHub CLI. Git needs HTTPS access to github.com for live fetches and pushes, even when the checkout uses SSH. The CLI uses the signed-in account and only manages its writable private non-fork repositories. Templates, archived, disabled, organisation and public repositories are outside the write scope.

Without settings the tool discovers the current checkout, including from a subdirectory. A personal settings file replaces that default. Put it in `~/.config/github-tidy/config.json` or under `$XDG_CONFIG_HOME/github-tidy/`. Never commit it. All fields are optional.

```json
{
  "checkouts": ["~/src/trail-guide", "~/src/atlas"],
  "exclude": ["example/atlas"],
  "keep": ["production-map", "review/design"]
}
```

Keep checkouts, settings, reports and build outputs under your home, the current working directory or a temporary directory. Paths are resolved before checking these boundaries. For an external drive, start from a trusted parent on that drive. Use absolute XDG directory settings and a regular, user-owned config file without shared write permissions. Use your own private output directory.

Explicit `--checkout PATH` entries join the configured list. Limit the job with positional repository names. `--all` selects the owned repositories found among those clones. It cannot find unregistered clones, cloud sessions, stashes or another person's unpublished work. If independent clones for the same repo are detected, reconcile their activity first.

## Decision rules

- A branch can qualify through Git ancestry or a merged PR at its exact head with the merge commit in retained history. The default branch and an unambiguously named working branch remain. Ambiguous directions block changes. An explicit `--integration` must contain the working target and never retargets PRs.
- Protection includes worktrees and detached tips, open PR heads and bases, PR descriptions mentioning the branch, local differences, upstream dependencies, protected branches, holding names and references in sampled project notes. A bounded GitHub event scan can veto recent activity. It cannot establish the creation date of every branch.
- A matching merged PR requires three days since commit and merge. Other branches require a local match and a tip at least 14 days old. Local matches are off by default. With `--include-local`, recent reflog activity and other branches tracking the candidate remain blockers. A matching branch's own remote tracking configuration is allowed.
- `--deep` simulates unresolved branches and non-draft internal PRs in temporary Git object storage. It lists conflicting paths, content changes and empty results. Simulations cannot verify runtime behaviour or distinguish intentionally reverted work. Duplicated files and old artifacts are review leads only.
- `--merge` requires an exact PR head, approval, clean merge state and successful checks. The repository must permit merge commits and leave merged branches intact. The PR must target the working branch. A merge selection suppresses branch retirement unless `--only` is also given. A merge is permanent history.
- The CLI never archives unique work under a new remote tag, rewrites a retained branch or removes working files. Existing Git hooks, automation, merge drivers, GitHub Actions and deployments may run on Git operations. Check the project before authorising changes.

## Readback

The run directory is printed first. Default locations are `~/Library/Application Support/GitHub Tidy/` on macOS and `~/.local/state/github-tidy/` on Linux, respecting `XDG_STATE_HOME` there. Set a private `--out PATH` outside repositories for another location. Files contain private material, including names, commit messages, worktree paths and excerpts. Git bundles include committed history, which may contain old secrets.

`report.md` provides the summary, `branches.csv` the per-branch decisions and `report.json` the precise evidence. Exit 0 means the requested scope was processed. Exit 1 indicates an incomplete or rejected run. Exit 2 denotes invalid arguments. Read any skipped entries. A reviewed preview restricts each repository's actions, original clone and target SHAs. The CLI refreshes permissions and eligibility. It does not run a saved list of commands. Restore and apply are separate modes.

## Recovery

Before branch deletion, the CLI restores a self-contained bundle into an empty temporary repository and checks its tips and connectivity. It also verifies local recovery refs under `refs/github-tidy/RUN/`. Allow space for the bundle and one unpacked copy. No uncommitted files, ignored files, submodule repositories or external LFS content are captured.

Retirement uses an atomic push with a lease per branch. Matching local names, when requested, are retired in a separate transaction. A multi-repository run is not globally atomic. No API can lock unrelated PR or checkout changes between checks. If interrupted, inspect GitHub, the report events and `git for-each-ref refs/github-tidy/` before retrying. Check for a running job before investigating any stale sync lock.

For ordinary recovery use the original clone and `github-tidy --restore "/path/to/apply-directory"`. Supply any original `--checkout` paths if needed. Narrow recovery to a named repository by supplying its name. Existing different tips block restoration. This restores names and commits, not local reflogs, PR state, deployments or merges.

To inspect one tip independently, clone the verified bundle into a new bare directory.

```sh
git clone --bare "/private/run/trail-guide.bundle" recovered.git
git -C recovered.git branch --list
```

That operation does not publish anything. Keep the bundle and private records until the recovery period is over.

## Privacy boundaries

The demo uses a temporary repository with synthetic data. Live operation calls GitHub.com through Git and the signed-in GitHub CLI. It reads the current account's repository inventory, then requests branch, event and pull request data for projects in scope. Missing Git history may be fetched into temporary storage. Only explicit apply or restore operations request remote changes. GitHub Tidy contains no telemetry client, model integration or report upload step.

Use trusted clones, configuration, Git hooks and credential helpers. A CI service, operating system backup, synced home folder or agent can separately capture files or terminal output. Command output can include account and repository names, paths and branch identifiers. Avoid posting it to public logs. Use your own account and an unsynced directory.

- Keep the configuration directory at mode `0700` and `config.json` at `0600`. The release contains no personal settings.
- The CLI creates a new owner-only run directory. It refuses live output inside ordinary Git checkouts or the skill folder. Use a location outside even bare repositories and synced folders.
- Reports still need exact branch names, local paths, file names, commit IDs and decision evidence. Project notes, commit subjects, PR titles and labels are evaluated in memory and omitted from saved reports by default. Only use `--include-context` when those excerpts belong on disk. The synthetic demo always shows its examples.
- Git and GitHub CLI error streams are discarded. If a live command fails, check `gh auth status`, repository access, local Git state and available disk space. Verify the result of any attempted write before rerunning it.
- The bundle contains committed history for the selected tips and can include old secrets. Permissions do not encrypt it. Recovery refs can be copied by a Git mirror. Keep both private. Never share a real run directory as a bug report. Use a minimal synthetic example with the tool, Git and Python versions.
