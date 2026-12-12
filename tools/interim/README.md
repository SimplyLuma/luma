# tools/interim

Checks, merges and mirroring for this repository, run on luma-build. CONTRIBUTING.md describes the flow.

## GitHub pull requests and the GitLab mirror

| File | Installed as | Job |
| --- | --- | --- |
| `luma-github-prs.timer`, `.service` | `/etc/systemd/system/` | every 5 minutes: `github-prs.sh` |
| `github-prs.sh` | `$D/` | starts checks for new heads of open pull requests from branches of this repository; drafts and forks are skipped |
| `github-sync.sh` | `$D/` | fetches GitHub branches into the merge repository; never `main` |
| `github-pr-job.sh` | `$D/` | `checks`, `merge` and `result` for one pull request; `luma-pr.sh` calls it |
| `post-receive` | `/srv/dev-storage/git/luma.git/hooks/` | pushes `main` and tags to GitHub and GitLab |
| `luma-forge-mirror.timer`, `.service` | `/etc/systemd/system/` | every 10 minutes: `forge-mirror.sh` |
| `forge-mirror.sh` | `$D/` | pushes GitHub branches and tags to gitlab.com/simplyluma, fast-forward only |

`$D` is `/srv/dev-storage/projects/luma-interim`. The installed files are copies; after a change here lands, install it by hand (`install -m 0755`, units `0644`, then `systemctl daemon-reload`).

- `$D/PAUSED` stops new checks and merges while it exists; its first line is shown as the reason.
- `$D/github-prs/<number>-<sha>` marks a head whose checks were started. Remove it to run them again.
- `$D/forge-mirror.private` lists the private repositories to mirror, in the columns of `forge-mirror.sh`.
- Keys are on luma-build only: `github-luma` (write) and one read-only deploy key per private repository, as hosts in `/root/.ssh/config`.
