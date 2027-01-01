# GitHub Tidy

A one-off branch review for people working across multiple checkouts, long-lived integration branches and parallel coding sessions. Run it from a terminal or give the bundled skill to a local coding agent. The default is a read-only preview.

## Which tool should I use?

- **Which branches can I retire?** GitHub Tidy checks your private GitHub repos for merged branches, open pull requests and active worktrees. The default preview is read-only. If you choose to delete branches, Tidy tests the backup first.
- **Which changes should I keep?** [Git Remainder](https://github.com/silicon1234/git-remainder) rehearses merges locally and lets you export selected files as a verified patch. It never deletes branches.

If Tidy flags a branch for review and you only need one test file, use Remainder to [recover that file](https://github.com/silicon1234/git-remainder#recover-a-file) without merging the whole branch.

## Try it offline

From the unpacked folder, run the demo. It needs Git and Python, with no GitHub login or model.

```sh
./github-tidy --demo
```

The demo builds a disposable Git history and uses synthetic PR metadata. It shows why each branch belongs in a different group.

| Example | Outcome | Evidence |
| --- | --- | --- |
| `feature/trail-search` | Eligible | Its exact tip landed in main through PR #7. |
| `feature/maps` | Keep | Draft PR #9 is still open. |
| `experiment/units` | Review | A simulated merge conflicts in `units.txt`. |
| `main` | Keep | It is the default and checked-out branch. |

## Install

Use macOS or Linux with Git 2.43+, Python 3.10+ and GitHub CLI. For live work, sign in with `gh auth login` and configure Git HTTPS access. No Python dependencies or API keys are required. Run these commands from the extracted `github-tidy` directory for a new installation.

```sh
mkdir -p "$HOME/.local/bin" "$HOME/.codex/skills"
dest="$HOME/.codex/skills/github-tidy"
mkdir "$dest" && cp -R LICENSE SKILL.md github-tidy agents scripts references "$dest/"
ln -s "$HOME/.codex/skills/github-tidy/github-tidy" "$HOME/.local/bin/github-tidy"
```

Keep the scripts with the launcher. If using Claude Code, the same directory can live at `~/.claude/skills/github-tidy` instead. Add `~/.local/bin` to your shell path if needed. Check for existing installations before copying.

## Privacy

Live runs operate on writable private GitHub.com repositories owned by the signed-in user. GitHub Tidy leaves public repositories alone. Reports stay on the machine and omit project excerpts, commit subjects, PR titles and labels by default. The tool still uses these details to protect work. To save them locally as well, add `--include-context`.

Reports can identify private projects, people and files. Recovery bundles can contain the complete history of a retired tip. Keep them outside repositories and synced folders. See [privacy boundaries](references/operation.md#privacy-boundaries) before a live run.

## One pass

From a trusted clone, use your own repository name in place of `example/trail-guide`.

```sh
github-tidy example/trail-guide --deep
```

Open the printed report. Review unresolved changes, confirm the integration branch and check active sessions. To retire exactly the candidates in that preview, repeat the scope with the preview directory.

```sh
github-tidy example/trail-guide --deep --apply --reviewed "/path/to/preview"
```

Keep `--reviewed` to stop if the proposed actions or target commits change. Running `--apply` alone with a named repository or `--all` executes a fresh plan immediately.

Every deletion batch gets a restore-tested Git bundle, local recovery refs and a verification record. No branch retirement takes place if bundle verification fails. The CLI does not automatically merge PRs. It leaves unique work in place.

| To do this | Use |
| --- | --- |
| Audit configured private clones | `github-tidy --deep` |
| Restrict a named repository to a branch | `--only feature/search` |
| Protect additional work | `--keep team/testing` |
| Recognise a newer integration line | `--integration build/next` |
| Consider matching inactive local names too | `--include-local` |
| Restore a retirement batch | `github-tidy --restore "/path/to/apply-run"` |

With the skill installed, ask your agent to “Use GitHub Tidy to review this project, protect active work and explain what each remaining branch contributes.” Explicitly ask for cleanup when you want changes.

**Keep the generated reports and bundles private.** They can include source history and repository metadata. Read [operation and recovery](references/operation.md) for configuration, merge requirements, safety limits and recovery. Run the offline integration suite with `python3 -B scripts/test_tidy.py`.

## Build and check a release

From a clean source folder, run the tests and build into a new directory.

```sh
python3 -B scripts/test_tidy.py
python3 -B scripts/package_release.py ../dist
(cd ../dist && shasum -a 256 -c github-tidy-*.zip.sha256)
```

The builder includes only the named source files, rejects linked inputs and leaves out Git history and personal metadata. Review the contents of those files separately. The checksum covers the ZIP. The workflow runs offline tests and a local build without publishing anything.

## Licence

[MIT](LICENSE)
