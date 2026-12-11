# nunit-v4-engine

Progress display for the 4.0 release of the NUnit engine and console
([nunit/nunit-console](https://github.com/nunit/nunit-console) and related repositories).

The page here is generated from the project's issues and published with GitHub Pages.
It's a temporary repository, kept for the life of the 4.0 project.

## How it works

- The work and its estimates are kept in a private GitHub project owned by CharliePoole
  (fields Days, Estimate, Added, Why added, Removed, Why removed, Done, Note).
- `update.py` reads the project and each issue's state (closed, draft or ready pull request) and
  writes `progress.html`, plus `status.md` and `status.json` for local use.
- `settings.json` holds the baseline date, the start of work, display names, which project to read, and
  which of its views the warnings open (`"view"`: the one showing the fields the fixes need).
- `settings.json` also gives, for each repo, the range of milestones that count for 4.0, in semver
  order (4.0.0-beta.7 < 4.0.0-beta.100 < 4.0.0). `from` is included. `before` is excluded: use it for
  repos with a beta cycle, so that betas added later count without a change here, and the release
  milestone itself (which holds only work found by reviewing the final beta) is accepted for project
  items without counting as scope. `through` is included: use it for repos that release the target
  directly, such as the agents and loaders. Names that aren't versions never count. Each run compares
  the counted milestones with the project and shows a "Needs attention" warning for: an issue in a
  counted milestone that isn't in the project (unless it closed before the baseline); a project item
  whose issue is in no counted milestone; an issue in a counted milestone that was closed without action
  (not planned, duplicate, or labelled Won't Fix, Duplicate or Invalid); and an open release milestone
  with a two-part version. `no_milestone` lists project items allowed to have no milestone.
- The page opens in the public view. `#team` adds the board, the scope changes and a Maintenance card
  (the warnings, each linked to where it's fixed, and how to refresh the page); `#forecast` adds only the
  forecast button. The browser remembers the last view asked for; `#public` forgets it.
- `baseline.json` is the original plan: every item and its Days at the baseline. It's written once,
  never by the workflow. Each run warns when the project disagrees with it: an item with no Added date
  that isn't in the plan, a planned item with an Added date or different Days, or a planned item that
  has left the project. Change it only if the plan itself is restated.
- `estimates.json` is the copy of the estimates as last read. When an estimate changes in the
  project, the next run shows a "Needs attention" warning on the page, then records the new value.
- `text/` holds the page's static text (see `text/README.txt`).
- The workflow in `.github/workflows/publish.yml` runs hourly (at 17 minutes past),
  when the generator changes, and on demand (Actions → Publish progress page → Run workflow).
  It publishes `progress.html` as the site's `index.html` and commits `estimates.json` back.

## Running it locally

Needs Python 3 and the GitHub CLI (`gh`), signed in with the `project` scope
(`gh auth refresh -s project`). Then, from the repository folder:

```
python update.py
```

and open `progress.html`.

`python -m unittest` runs the tests of the checks and the chart. `python examples.py` writes
`examples.html`, a page with made-up data that gives every warning, for reviewing what they say
(open it with `#team`); it reads nothing from GitHub.

GitHub pauses scheduled workflows in a public repository after 60 days without a commit. Commits
here come only from estimate changes, so if the page stops updating, re-enable the workflow in the
Actions tab.

## Renewing the token

The workflow reads the project with `PROJECT_TOKEN`, a classic personal access token belonging to the
project's owner, with only the `read:project` scope. It expires (90 days when last set). When it does,
the scheduled run fails with a message saying so, GitHub emails the owner, and the page keeps its
previous version. To renew it:

1. At <https://github.com/settings/tokens/new>, create a classic token with only `read:project`
   ticked, and copy it.
2. In this repository, Settings → Secrets and variables → Actions, edit `PROJECT_TOKEN` and paste
   the new token.
3. Run the workflow (Actions → Publish progress page → Run workflow) to check it.
4. Delete the old token at <https://github.com/settings/tokens>.
