"""Refresh the 4.0 tracking views from the GitHub project and GitHub issues.

Usage (from this folder):  python update.py
Reads settings.json (dates, names, which project, the 4.0 milestones), baseline.json (the original plan)
and the project's items and fields, and checks that the project agrees with the plan and the milestones.
Writes status.json (what GitHub reported), estimates.json (the estimates as read, to spot edits),
status.md and progress.html (the page published as index.html).
Needs the GitHub CLI (gh), signed in with the 'project' scope.
"""

import json
import math
import re
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACIFIC = timezone(timedelta(hours=-8))  # Dec-Feb is all standard time


def gh_json(args):
    out = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8")
    if out.returncode != 0:
        if "401" in out.stderr or "Bad credentials" in out.stderr:
            sys.exit("GitHub rejected the token (HTTP 401). It has probably expired: renew PROJECT_TOKEN "
                     "as described in README.md. The published page keeps its previous version.")
        raise RuntimeError(f"gh {' '.join(args)} failed: {out.stderr.strip()}")
    return json.loads(out.stdout)


def split_ref(ref):
    repo, number = ref.split("#")
    return repo, int(number)


def local_date(iso):
    if not iso:
        return None
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(PACIFIC).date()


PROJECT_QUERY = """query($owner:String!,$number:Int!,$after:String){user(login:$owner){projectV2(number:$number){
  items(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{isArchived databaseId
    content{__typename ... on Issue{number repository{nameWithOwner}} ... on DraftIssue{title}}
    fieldValues(first:30){nodes{
      ... on ProjectV2ItemFieldNumberValue{number field{... on ProjectV2FieldCommon{name}}}
      ... on ProjectV2ItemFieldTextValue{text field{... on ProjectV2FieldCommon{name}}}
      ... on ProjectV2ItemFieldDateValue{date field{... on ProjectV2FieldCommon{name}}}
      ... on ProjectV2ItemFieldSingleSelectValue{name field{... on ProjectV2FieldCommon{name}}}}}}}}}}"""


class ProjectFix(str):
    """A warning that's fixed in the GitHub project. url opens the item there, or the project's view
    when there's no item to open."""

    def __new__(cls, text, url=None):
        warning = super().__new__(cls, text)
        warning.url = url
        return warning


def fix(text, url):
    """The warning, as a ProjectFix when there's a project link for it."""
    return ProjectFix(text, url) if url else text


def project_url(project, item_id=None):
    """The project's view (settings.json "view": the one with the fields the fixes need), or an item in it."""
    url = f"https://github.com/users/{project['owner']}/projects/{project['number']}/views/{project.get('view', 1)}"
    return f"{url}?pane=issue&itemId={item_id}" if item_id else url


def fetch_items(project, warnings, no_days=None, undated=None):
    """The workload: one entry per project item, in the shape the rest of this script uses.
    Items without Days are left out; their labels are added to no_days if given. Issues among them go
    to undated if it's given, for check_undated once their status is known (optional items may have no
    Days until someone starts them); otherwise they get a warning here."""
    items, after = [], None
    while True:
        args = ["api", "graphql", "-f", f"query={PROJECT_QUERY}", "-f", f"owner={project['owner']}",
                "-F", f"number={project['number']}"] + (["-f", f"after={after}"] if after else [])
        page = gh_json(args)["data"]["user"]["projectV2"]["items"]
        for node in page["nodes"]:
            content = node.get("content") or {}
            if node["isArchived"] or content.get("__typename") not in ("Issue", "DraftIssue"):
                continue
            values = {}
            for v in node["fieldValues"]["nodes"]:
                name = (v.get("field") or {}).get("name")
                if name:
                    values[name] = next(v[k] for k in ("number", "text", "date", "name") if k in v)
            if content["__typename"] == "Issue":
                item = {"ref": f"{content['repository']['nameWithOwner']}#{content['number']}"}
            else:
                item = {"title": content["title"]}
            label = item.get("ref") or item["title"]
            url = project_url(project, node["databaseId"]) if node.get("databaseId") else None
            if url:
                item["project_url"] = url
            if values.get("Days") is None:
                if undated is not None and "ref" in item:
                    undated.append(item)
                else:
                    warnings.append(no_days_warning(item))
                if no_days is not None:
                    no_days.add(label)
                continue
            days = values["Days"]
            item["days"] = int(days) if float(days).is_integer() else days
            if values.get("Estimate") == "Provisional":
                item["provisional"] = True
            if values.get("Added"):
                item["added"] = values["Added"]
            if values.get("Why added"):
                item["reason"] = values["Why added"]
            if values.get("Removed"):
                item["removed"] = {"date": values["Removed"], "reason": values.get("Why removed", "")}
            if "title" in item:
                item["done"] = values.get("Done")
            if values.get("Note"):
                item["note"] = values["Note"]
            items.append(item)
        if not page["pageInfo"]["hasNextPage"]:
            return items
        after = page["pageInfo"]["endCursor"]


ESTIMATE_FIELDS = ("days", "provisional", "added", "removed", "done")


def no_days_warning(item):
    label = item.get("ref") or item["title"]
    return fix(f"{label} has no Days in the project, so it isn't counted.", item.get("project_url"))


def check_undated(undated, status):
    """Warnings for issues without Days. An optional item needs none until someone starts it."""
    warnings = []
    for item in undated:
        s = status.get(item["ref"], {})
        if is_optional(s.get("milestone")) and not item.get("added"):
            if s.get("state") == "OPEN" and not s.get("assignees") and not s.get("open_prs"):
                continue
            warnings.append(fix(f"{item['ref']} is optional work that has been started but has no Days in the "
                                "project: estimate it, or it isn't counted when it's finished.", item.get("project_url")))
        else:
            warnings.append(no_days_warning(item))
    return warnings


def estimate_record(items):
    """The estimates as saved in estimates.json: each item's fields that matter, keyed by issue or title."""
    return {(i.get("ref") or i["title"]): {k: i[k] for k in ESTIMATE_FIELDS if i.get(k) is not None} for i in items}


def short_date(value):
    return f"{date.fromisoformat(value):%d %b}"


def field_changes(before, now):
    """What changed in one item's estimate fields, as phrases ("Days changed from 3 to 4")."""
    phrases = []
    if before.get("days") != now.get("days"):
        phrases.append(f"Days changed from {before.get('days')} to {now.get('days')}")
    if before.get("provisional") != now.get("provisional"):
        phrases.append("the estimate is now provisional" if now.get("provisional")
                       else "the estimate is no longer provisional")
    for field, label in (("added", "Added"), ("removed", "Removed"), ("done", "Done")):
        old, new = before.get(field), now.get(field)
        old, new = [v["date"] if isinstance(v, dict) else v for v in (old, new)]
        if old == new:
            continue
        if old is None:
            phrases.append(f"{label} was set to {short_date(new)}")
        elif new is None:
            phrases.append(f"{label} was cleared (it was {short_date(old)})")
        else:
            phrases.append(f"{label} changed from {short_date(old)} to {short_date(new)}")
    return phrases


def joined(phrases):
    if len(phrases) <= 2:
        return " and ".join(phrases)
    return ", ".join(phrases[:-1]) + ", and " + phrases[-1]


def estimate_changes(before, items, view_url=None):
    """Notes on what changed in the project since the last run's copy of the estimates. Usually the
    change was intended, so each says how to undo it if not, with a link to the item (or the project)."""
    now = estimate_record(items)
    urls = {(i.get("ref") or i["title"]): i.get("project_url") for i in items}
    notes = []
    for k in sorted(set(before) | set(now)):
        if before.get(k) == now.get(k):
            continue
        if k not in now:
            days = before[k].get("days")
            notes.append(fix(f"{k} ({days} day{'s' if days != 1 else ''}) was deleted from the project. If that "
                             "wasn't intended, put it back. To drop planned work, give it a Removed date instead "
                             "of deleting it.", view_url))
        elif k not in before:
            provisional = ", provisional" if now[k].get("provisional") else ""
            notes.append(fix(f"{k} was added to the project with {now[k].get('days')} Days{provisional}. "
                             "If that wasn't intended, remove it.", urls.get(k)))
        else:
            notes.append(fix(f"{k}: {joined(field_changes(before[k], now[k]))} since the last update. "
                             "If that wasn't intended, change it back.", urls.get(k)))
    return notes


def check_estimates(items, warnings, view_url=None):
    """Compare the estimates with the last run's copy (estimates.json, kept in git), so an edit in
    the project is noticed, then save the new copy."""
    path = HERE / "estimates.json"
    if path.exists():
        warnings += estimate_changes(json.loads(path.read_text(encoding="utf-8")), items, view_url)
    path.write_text(json.dumps(estimate_record(items), indent=2, sort_keys=True) + "\n", encoding="utf-8")


def check_baseline(items, plan, no_days, view_url=None, optional=()):
    """Compare the project with the original plan (baseline.json: each item and its Days at the
    baseline), which the page's baseline must match. Items with no Days already have a warning."""
    key = lambda i: i.get("ref") or i["title"]
    planned = plan["items"]
    found = {key(i): i for i in items}
    warnings = []
    for k, item in found.items():
        if k not in planned:
            if not item.get("added") and k not in optional:
                warnings.append(fix(f"{k} has no Added date but isn't in the original plan, so it's counted as "
                                    f"planned work ({item['days']} days). Give it an Added date and a Why added.",
                                    item.get("project_url")))
        elif item.get("added"):
            warnings.append(fix(f"{k} is in the original plan but has an Added date ({item['added']}). "
                                "Clear the Added date.", item.get("project_url")))
        elif item["days"] != planned[k]:
            warnings.append(fix(f"{k} has {item['days']} Days, but {planned[k]} in the original plan. "
                                f"Set it back to {planned[k]}: estimates aren't revised.", item.get("project_url")))
    for k, days in planned.items():
        if k not in found and k not in no_days:
            warnings.append(fix(f"{k} ({days} days) is in the original plan but not in the project. "
                                "Put it back, with a Removed date if it was dropped.", view_url))
    return warnings


NO_ACTION_REASONS = {"NOT_PLANNED": "not planned", "DUPLICATE": "a duplicate"}
NO_ACTION_LABELS = {"won't fix", "wontfix", "duplicate", "invalid"}
# A release milestone's name: a version, optionally with a pre-release suffix such as -beta.6. Other
# names (for example "4.0-Plus: Future Ideas") are parking lots and aren't checked.
VERSION_NAME = re.compile(r"^(\d+(?:\.\d+)*)(?:-((?:alpha|beta|rc|pre|dev)(?:\.\d+)*))?$")


def is_optional(title):
    """A milestone for optional work (its name ends in -Optional, such as 4.0-Optional): its items aren't
    part of the 4.0 commitment until they're finished, or committed by giving them an Added date."""
    return bool(title) and title.strip().lower().endswith("-optional")


def optional_refs(items, status):
    """The project items that are optional: in an -Optional milestone, with no Added date."""
    return {i["ref"] for i in items
            if "ref" in i and not i.get("added") and is_optional(status.get(i["ref"], {}).get("milestone"))}


def version_key(title):
    """A milestone name's place in semver order (4.0.0-beta.7 < 4.0.0-beta.100 < 4.0.0), or None if it
    isn't a version. A two-part version sorts as if it had a third part of 0."""
    match = VERSION_NAME.match(title.strip())
    if not match:
        return None
    numbers = [int(n) for n in match.group(1).split(".")]
    numbers += [0] * (3 - len(numbers))
    if match.group(2) is None:
        return (tuple(numbers), 1, ())
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in match.group(2).split("."))
    return (tuple(numbers), 0, parts)


def milestone_role(title, limits):
    """How a milestone counts under a repo's range in settings.json: "scope" if it holds 4.0 work
    (from "from", included, up to "before", excluded, or "through", included); "release" for the
    "before" bound itself, which holds work found by reviewing the final beta (accepted for project
    items, but not scope); None otherwise, including names that aren't versions."""
    key = version_key(title)
    if key is None or not limits:
        return None
    if key < version_key(limits["from"]):
        return None
    if "before" in limits:
        end = version_key(limits["before"])
        return "scope" if key < end else "release" if key == end else None
    return "scope" if key <= version_key(limits["through"]) else None


def fetch_milestones(config):
    """For the milestone checks: each listed repo's open milestone titles, and the issues in each of its
    milestones (open or closed) that its range counts."""
    data = {"open": {}, "issues": {}}
    for repo, limits in config.get("ranges", {}).items():
        milestones = gh_json(["api", f"repos/{repo}/milestones?state=all&per_page=100"])
        data["open"][repo] = [m["title"] for m in milestones if m["state"] == "open"]
        data["issues"][repo] = {}
        for m in milestones:
            if milestone_role(m["title"], limits):
                data["issues"][repo][m["title"]] = gh_json(
                    ["issue", "list", "--repo", repo, "--milestone", m["title"], "--state", "all", "--limit", "500",
                     "--json", "number,title,state,stateReason,closedAt,labels"])
    return data


def check_milestones(items, status, data, config, baseline, view_url=None):
    """Warnings that keep the project and the 4.0 milestones in step:
    1. an issue in a scope milestone that isn't in the project (unless it closed before the baseline);
    2. a project item whose issue isn't in a counted milestone (moved out, or outside its repo's range);
    3. an issue in a counted milestone that was closed without action (it belongs out of the milestone);
    4. a release milestone whose version has fewer than three parts (the build scripts need three)."""
    warnings = []
    ranges = {repo.lower(): limits for repo, limits in config.get("ranges", {}).items()}
    in_project = {i["ref"].lower() for i in items if "ref" in i}

    def no_action(issue):
        if issue["state"] != "CLOSED":
            return None
        if issue.get("stateReason") in NO_ACTION_REASONS:
            return f"was closed as {NO_ACTION_REASONS[issue['stateReason']]}"
        for label in issue.get("labels", []):
            if label["name"].lower() in NO_ACTION_LABELS:
                return f"is labelled {label['name']}"
        return None

    for repo, by_title in data["issues"].items():
        for title, issues in by_title.items():
            role = milestone_role(title, ranges.get(repo.lower()))
            if role is None:
                continue
            for issue in issues:
                ref = f"{repo}#{issue['number']}"
                why = no_action(issue)
                if why:
                    warnings.append(f"{ref} {why} but is still in milestone {title}: move it out.")
                elif role == "scope" and ref.lower() not in in_project:
                    closed = local_date(issue.get("closedAt"))
                    if closed is None or closed > baseline:
                        warnings.append(fix(f"{ref} ({issue['title']}) is in milestone {title} but not in the "
                                            "project: add it with an estimate, or move it out of the milestone.",
                                            view_url))

    exceptions = {r.lower() for r in config.get("no_milestone", [])}
    for item in items:
        if "ref" not in item or item.get("removed") or item["ref"].lower() in exceptions:
            continue
        repo = item["ref"].split("#")[0]
        s = status.get(item["ref"], {})
        milestone = s.get("milestone")
        if is_optional(milestone):
            # Optional work needs no milestone change until it's finished; then it belongs in the release
            # milestone, so the release notes list it.
            if s.get("state") == "CLOSED" and s.get("reason") in (None, "COMPLETED"):
                # The next release: the earliest open milestone in the repo's range (beta.6 before it's
                # released, then 4.0.0), or the range's release if none is open.
                limits = ranges.get(repo.lower()) or {}
                open_titles = next((t for r, t in data["open"].items() if r.lower() == repo.lower()), [])
                counted = [t for t in open_titles if milestone_role(t, limits)]
                release = (min(counted, key=version_key) if counted
                           else limits.get("before") or limits.get("through"))
                where = f"milestone {release}" if release else "its 4.0 release milestone"
                added = "" if item.get("added") else f" and set Added to {short_date(s['closed'])}"
                warnings.append(fix(f"{item['ref']} was finished in milestone {milestone}: move it to {where}{added}, "
                                    "so the release notes list it.", item.get("project_url")))
            continue
        if milestone is None:
            warnings.append(fix(f"{item['ref']} is in the project but has no milestone: record it as removed, "
                                "or put it back in its milestone.", item.get("project_url")))
        elif milestone_role(milestone, ranges.get(repo.lower())) is None:
            warnings.append(fix(f"{item['ref']} is in the project but its milestone is {milestone}, which isn't "
                                "counted for 4.0: record it as removed, or move it back into a 4.0 milestone.",
                                item.get("project_url")))

    for repo, titles in data["open"].items():
        for title in titles:
            match = VERSION_NAME.match(title)
            if match and match.group(1).count(".") < 2:
                warnings.append(f"{repo} milestone '{title}' has a two-part version; the build scripts need "
                                "three (for example 4.0.0).")
    return warnings


def fetch_status(items):
    """Ask GitHub for each issue's state, and which open PRs would close it."""
    status = {}
    repos = sorted({split_ref(i["ref"])[0] for i in items if "ref" in i})
    open_prs = defaultdict(list)
    for repo in repos:
        prs = gh_json(["pr", "list", "--repo", repo, "--state", "open", "--limit", "100",
                       "--json", "number,author,isDraft,closingIssuesReferences"])
        for pr in prs:
            for issue in pr["closingIssuesReferences"]:
                target = f"{issue['repository']['owner']['login']}/{issue['repository']['name']}#{issue['number']}"
                open_prs[target.lower()].append({"pr": f"{repo}#{pr['number']}", "author": pr["author"]["login"],
                                                 "draft": pr.get("isDraft", False)})
    for item in items:
        if "ref" not in item:
            continue
        repo, number = split_ref(item["ref"])
        data = gh_json(["issue", "view", str(number), "--repo", repo,
                        "--json", "title,state,stateReason,closedAt,milestone,assignees"])
        status[item["ref"]] = {
            "title": data["title"],
            "state": data["state"],
            "reason": data.get("stateReason"),
            "closed": str(local_date(data.get("closedAt"))) if data.get("closedAt") else None,
            "closed_by": closed_by(repo, number) if data["state"] == "CLOSED" else None,
            "milestone": (data.get("milestone") or {}).get("title"),
            "assignees": [a["login"] for a in data.get("assignees", [])],
            "open_prs": open_prs.get(item["ref"].lower(), []),
        }
    return status


def closed_by(repo, number):
    """Who did the work: the author of the PR that closed the issue, else whoever closed it."""
    owner, name = repo.split("/")
    query = ("query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){"
             "issue(number:$number){timelineItems(itemTypes:CLOSED_EVENT,last:1){nodes{"
             "... on ClosedEvent{actor{login} closer{... on PullRequest{number author{login}}}}}}}}}")
    data = gh_json(["api", "graphql", "-f", f"query={query}", "-f", f"owner={owner}",
                    "-f", f"name={name}", "-F", f"number={number}"])
    nodes = data["data"]["repository"]["issue"]["timelineItems"]["nodes"]
    if not nodes:
        return None
    event = nodes[0]
    closer = event.get("closer") or {}
    if closer.get("author"):
        return {"login": closer["author"]["login"], "pr": f"{repo}#{closer['number']}"}
    return {"login": (event.get("actor") or {}).get("login"), "pr": None}


def classify(item, status, warnings):
    """Return (state, done_date) where state is done, removed, review, in_progress or open."""
    if item.get("removed"):
        return "removed", date.fromisoformat(item["removed"]["date"])
    if "ref" not in item:
        done = item.get("done")
        return ("done", date.fromisoformat(done)) if done else ("open", None)
    s = status[item["ref"]]
    if s["state"] == "CLOSED":
        if s["reason"] not in (None, "COMPLETED"):
            warnings.append(fix(f"{item['ref']} was closed as {s['reason']}: record it as removed, or it counts as done.",
                                item.get("project_url")))
        return "done", date.fromisoformat(s["closed"])
    if any(not p.get("draft") for p in s["open_prs"]):
        return "review", None
    # Started: a draft PR, or anyone assigned. (On this team, an issue is assigned when work starts;
    # Charlie unassigns any he has only reserved.)
    return ("in_progress", None) if s["open_prs"] or s["assignees"] else ("open", None)


def week_ends(start, today):
    """Sundays after the baseline date, up to and including the week containing today."""
    end = start + timedelta(days=(6 - start.weekday()))
    ends = []
    while True:
        ends.append(end)
        if end >= today:
            return ends
        end += timedelta(days=7)


def compute(workload, status, today):
    warnings = []
    baseline_date = date.fromisoformat(workload["baseline_date"])
    rows = []
    optional = optional_refs(workload["items"], status)
    for item in workload["items"]:
        gh = status.get(item.get("ref"), {})
        added = date.fromisoformat(item["added"]) if item.get("added") else None
        extra = {}
        if item.get("ref") in optional:
            # Not committed: left out until finished, then added and burned on the day it closed.
            if gh["state"] == "CLOSED":
                if gh.get("reason") not in (None, "COMPLETED"):
                    continue
                state = "done"
                when = added = date.fromisoformat(gh["closed"])
            else:
                state, when = "optional", None
                extra["activity"] = classify(item, status, warnings)[0]
            extra["optional"] = True
        else:
            state, when = classify(item, status, warnings)
        rows.append({**item, "state": state, "when": when, "added_on": added, "gh": gh, **extra})

    counted = [r for r in rows if r["state"] != "optional"]
    baseline = sum(r["days"] for r in counted if not r["added_on"])

    def bar_at(day):
        added = sum(r["days"] for r in counted if r["added_on"] and r["added_on"] <= day)
        removed = sum(r["days"] for r in counted if r["state"] == "removed" and r["when"] <= day)
        burned = sum(r["days"] for r in counted if r["state"] == "done" and r["when"] <= day)
        gone = lambda r: r["state"] in ("done", "removed") and r["when"] <= day
        orig_left = sum(r["days"] for r in counted if not r["added_on"] and not gone(r))
        added_left = sum(r["days"] for r in counted if r["added_on"] and r["added_on"] <= day and not gone(r))
        return {"top": baseline - burned, "bottom": -(added - removed),
                "remaining": baseline + added - removed - burned,
                "burned": burned, "added": added, "removed": removed,
                "orig_left": orig_left, "added_left": added_left}

    # x is the point's position on the chart, in weeks from the Monday that begins week 1, each point
    # at the end of its day: Start at the end of the baseline day (week 1 is short when work began
    # mid-week), a complete week at its end, the current week at today (so a week that has just begun
    # isn't drawn as a week without progress).
    ends = week_ends(baseline_date, today)
    start_x = 1 - (ends[0] - baseline_date).days / 7
    bars = [{"label": "Start", "end": baseline_date, "x": start_x, **bar_at(baseline_date)}]
    for n, end in enumerate(ends, start=1):
        partial = end > today
        point = bar_at(min(end, today))
        x = n - (end - today).days / 7 if partial else n
        bars.append({"label": f"Week {n}", "end": end, "partial": partial, "x": x, **point})
    # A point at the beta release, so the line stays level until it's out instead of rising from the
    # end of the week before.
    released = (workload.get("beta") or {}).get("released")
    if released and date.fromisoformat(released) < today:
        day = date.fromisoformat(released)
        bx = start_x + (day - baseline_date).days / 7
        if all(abs(b["x"] - bx) > 1e-9 for b in bars):
            bars.insert(sum(b["x"] < bx for b in bars),
                        {"label": workload["beta"].get("name", "beta"), "end": day, "x": bx, **bar_at(day)})
    # Work burned by the end of each day, for the rate before a release.
    bars[-1]["burned_by_day"] = {baseline_date + timedelta(days=d): bar_at(baseline_date + timedelta(days=d))["burned"]
                                 for d in range((today - baseline_date).days + 1)}
    return rows, baseline, bars, warnings


def static_text(name):
    """Paragraphs from text/<name>.txt, separated by blank lines, as HTML <p> elements."""
    raw = (HERE / "text" / f"{name}.txt").read_text(encoding="utf-8")
    paras = [" ".join(p.split()) for p in re.split(r"\n\s*\n", raw) if p.strip()]
    return "".join(f"<p>{p}</p>" for p in paras)


def issue_link(ref):
    repo, number = split_ref(ref)
    return f'<a href="https://github.com/{repo}/issues/{number}">{esc(ref)}</a>'


def esc(text):
    import html
    return html.escape(str(text), quote=True)


def pct(days, baseline):
    return round(days / baseline * 100)


def tile_figures(last, baseline):
    """The headline tiles' percentages of the original plan (left, done, net scope change) and the
    work-left tile's explanation, which shows how they fit together. Done is derived from the other
    two, so the sum shown always comes out exactly despite rounding."""
    left, net = pct(last["remaining"], baseline), pct(last["added"] - last["removed"], baseline)
    done = 100 + net - left
    scope = f" + {net}% added" if net > 0 else f" − {-net}% removed" if net < 0 else ""
    return left, done, net, f"of the original plan: 100%{scope} − {done}% done"


# Forecast assumptions (working days are 1/5 of a week). From the Dec 1 planning: a beta release takes
# 2 working days and the final release 3. The feedback period's length is decided when beta.6 is out;
# until then this is a guess. It's a minimum: 4.0 waits for the fixes the feedback brings.
RELEASE_DAYS = 2          # making one release (beta.6, then 4.0)
FEEDBACK_WEEKS = 2        # at least this long between beta.6 and 4.0: users review beta.6 and we fix what they find
BETA_RELEASE_WEEKS = FINAL_RELEASE_WEEKS = RELEASE_DAYS / 5
EARLY_DAYS = 14           # fewer days since work began than this (two weeks): say the forecast is unreliable


def projection(bars, work_start, today):
    """Where the forecast line starts (the last point, in week units on the chart's axis) and how many
    weeks it runs until no work is left at the average rate so far; None if there's no rate yet."""
    last = bars[-1]
    # Calendar days, weekends included: work gets done at weekends too.
    elapsed = (today - work_start).days + 1
    rate = last["burned"] / elapsed if elapsed > 0 else 0      # days of work per calendar day
    if not rate and last["remaining"]:
        return None
    weeks = last["remaining"] / (rate * 7) if last["remaining"] else 0
    return {"x": last["x"], "weeks": weeks, "rate": rate, "elapsed": elapsed, "today": today, "work_start": work_start}


def release_positions(bars, proj, baseline_date, released=None):
    """Where the forecast puts the end of the work, the beta release and 4.0, in weeks on the chart's
    axis. Before the beta: the work ends at the average rate so far, the beta follows it, and 4.0 follows
    the feedback period. Once the beta is out (released, a date), it stays at its date, and 4.0 comes at the
    end of the feedback period or when the work left is done, whichever is later. After the beta the rate
    stays the average before it: fixes can't be made before they're reported, so the burn after the beta
    measures how fast feedback arrives, not how fast the team works."""
    if proj is None:
        return None
    last, today = bars[-1], proj["today"]
    x_of = lambda d: bars[0]["x"] + (d - baseline_date).days / 7
    rate = proj["rate"]
    out = released is not None and released <= today
    if out:
        before = (released - proj["work_start"]).days + 1
        rate = last["burned_by_day"].get(released, 0) / before if before > 0 else 0
    complete = proj["x"] + (last["remaining"] / rate / 7 if last["remaining"] and rate else 0)
    beta = x_of(released) if out else complete + BETA_RELEASE_WEEKS
    final = max(beta + FEEDBACK_WEEKS, complete) + FINAL_RELEASE_WEEKS
    return {"complete": complete, "beta": beta, "final": final, "released": out, "rate": rate}


def area_svg(bars, baseline, narrow=False, proj=None):
    """Stacked-area burndown in percent of the original plan. Bottom band: original scope left;
    top band: added scope left; top edge: total left. Removals are marked where they happen.
    The narrow version is drawn for phones, with short week labels."""
    width, height = (360, 280) if narrow else (720, 340)
    left, right, top_pad, bottom_pad = (40, 36, 16, 34) if narrow else (48, 56, 20, 40)
    p = lambda d: d / baseline * 100
    pts = [{"x": b["x"], "orig": p(b["orig_left"]),
            "added": p(b["added_left"]), "removed": b["removed"]} for b in bars]
    n = max(math.ceil(pts[-1]["x"]), 10)
    if proj:
        beta, final, beta_name = proj["beta"], proj["final"], proj.get("beta_name", "beta.6")
        n = max(n, math.ceil(final))
    hi = max(110, max(q["orig"] + q["added"] for q in pts) + 5)
    plot_h = height - top_pad - bottom_pad
    x = lambda i: left + i / n * (width - left - right)
    y = lambda v: top_pad + (hi - v) / hi * plot_h
    parts = []
    for v in range(0, int(hi) + 1, 20):
        parts.append(f'<line x1="{left}" x2="{width - right}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                     f'<text x="{left - 6}" y="{y(v) + 4:.1f}" class="tick" text-anchor="end">{v}%</text>')

    def band(lower, upper, cls):
        top = " ".join(f"{x(q['x']):.1f},{y(upper(q)):.1f}" for q in pts)
        bottom = " ".join(f"{x(q['x']):.1f},{y(lower(q)):.1f}" for q in reversed(pts))
        return f'<polygon points="{top} {bottom}" class="{cls}"/>'

    parts.append(band(lambda q: 0, lambda q: q["orig"], "a-orig"))
    parts.append(band(lambda q: q["orig"], lambda q: q["orig"] + q["added"], "a-added"))
    edge = " ".join(f"{x(q['x']):.1f},{y(q['orig'] + q['added']):.1f}" for q in pts)
    parts.append(f'<polyline points="{edge}" class="edge"/>')
    label_end = 0  # the right edge of the last "removed from the plan" label, by estimate
    for i in range(1, len(pts)):
        step = pts[i]["removed"] - pts[i - 1]["removed"]
        if step > 0:
            mx = x(pts[i]["x"])
            label_end = mx + 4 + len(f"−{p(step):.0f}% removed from the plan") * 6.5
            parts.append(f'<line x1="{mx:.1f}" x2="{mx:.1f}" y1="{y(hi - 2):.1f}" y2="{y(0):.1f}" class="marker"/>'
                         f'<text x="{mx + 4:.1f}" y="{y(hi - 2) + 12:.1f}" class="marker-label">'
                         f'−{p(step):.0f}% removed from the plan</text>')
    last = pts[-1]
    lx, ly = x(last["x"]), y(last["orig"] + last["added"])
    parts.append(f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="3.5" class="dot"/>'
                 f'<text x="{lx + 6:.1f}" y="{ly - 6:.1f}" class="value">{last["orig"] + last["added"]:.0f}%</text>')
    # Every week is labelled, centred between its tick marks (a week runs from one tick to the next).
    for i in range(1, n + 1):
        label = f"W{i}" if narrow else f"Week {i}"
        parts.append(f'<text x="{x(i - 0.5):.1f}" y="{height - 14}" class="tick" text-anchor="middle">{label}</text>')
    if proj:
        # Dashed forecast: from today's total, straight down at the average rate so far, to zero.
        x0, y0 = x(proj["x"]), y(last["orig"] + last["added"])
        x1 = x(proj["complete"])
        parts.append(f'<line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x1:.1f}" y2="{y(0):.1f}" class="forecast"/>')
        # Two callouts, alike: a dot on the baseline, a line up from it, and a boxed label that starts at
        # the line and extends right. The end of the dashed line marks when the work is complete; it isn't
        # labelled, because it can come before or after the beta. The beta always comes before 4.0.
        bh = 20 if narrow else 22
        # On the narrow chart the releases are close together, so each gets its own height; a box that
        # would run off the right edge goes to the left of its line.
        rises = (60, 32) if narrow else (40, 40)
        for (at, name), rise in zip(((beta, beta_name), (final, "4.0")), rises):
            cx, by = x(at), y(0) - rise
            bw = len(name) * (6.4 if narrow else 7.2) + 12
            bx = cx - 4 if cx - 4 + bw <= width - 2 else cx + 4 - bw
            # Keep clear of the figure beside the last point (its text sits at lx + 6, ly - 6).
            if bx < lx + 34 and lx + 6 < bx + bw and by < ly - 6 and ly - 18 < by + bh:
                by = ly - 20 - bh
            parts.append(f'<line x1="{cx:.1f}" y1="{by + bh:.1f}" x2="{cx:.1f}" y2="{y(0):.1f}" class="callout"/>'
                         f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.0f}" height="{bh}" rx="4" class="callout-box"/>'
                         f'<text x="{bx + 6:.1f}" y="{by + bh / 2 + 4:.1f}" class="release-label">{name}</text>'
                         f'<circle cx="{cx:.1f}" cy="{y(0):.1f}" r="3.5" class="release-dot"/>')
        # Assumptions box in the empty upper right, styled like the callouts: two bullets, then the
        # early-estimate warning (unbulleted) while there's little data. Each line is (bullet?, indent?, text).
        if narrow:
            lines = [(True, f"Each release: {RELEASE_DAYS} days."), (True, f"{FEEDBACK_WEEKS}+ weeks from {beta_name} to 4.0"),
                     (False, "for review and bug fixes.")]
        else:
            lines = [(True, f"Each release takes {RELEASE_DAYS} days."),
                     (True, f"At least {FEEDBACK_WEEKS} weeks between {beta_name} and 4.0 to review"),
                     (False, "the release, longer if the fixes need it.")]
        if proj.get("released"):
            lines.append((True, f"The average rate before {beta_name}." if narrow else
                          f"The forecast uses the average rate before {beta_name}."))
        lines = [(b, True, t) for b, t in lines]
        if proj["elapsed"] < EARLY_DAYS:
            days = f'{proj["elapsed"]} day{"s" if proj["elapsed"] != 1 else ""}'
            lines += ([(False, "warn", "Early estimate, with only"), (False, "warn", f"{days} since work began.")]
                      if narrow else [(False, "warn", f"Early estimate, with only {days} since work began.")])
        fs, lh, cw, ind = (10, 13, 5.4, 9) if narrow else (12, 16, 6.3, 11)
        aw = max(len(t) * cw + (ind if indent is True else 0) for _, indent, t in lines) + 16
        ah = (len(lines) + 1) * lh + 10
        ax, ay = width - right - aw, top_pad + 2
        if label_end > ax:
            ay = y(hi - 2) + 20  # below the label, which would otherwise be covered
        parts.append(f'<rect x="{ax:.1f}" y="{ay:.1f}" width="{aw:.0f}" height="{ah}" rx="4" class="callout-box"/>'
                     f'<text x="{ax + 8:.1f}" y="{ay + lh:.1f}" class="release-label" style="font-size:{fs}px">Assumptions</text>')
        for k, (bullet, indent, t) in enumerate(lines, 2):
            ty = ay + k * lh
            if bullet:
                parts.append(f'<text x="{ax + 8:.1f}" y="{ty:.1f}" class="assume" style="font-size:{fs}px">•</text>')
            parts.append(f'<text x="{ax + 8 + (ind if indent is True else 0):.1f}" y="{ty:.1f}" '
                         f'class="{"assume warn" if indent == "warn" else "assume"}" '
                         f'style="font-size:{fs}px">{esc(t)}</text>')
    parts.append(f'<line x1="{left}" x2="{width - right}" y1="{y(0):.1f}" y2="{y(0):.1f}" class="axis"/>')
    # Tick marks at each week's end, so the forecast points read against the weeks.
    tick = 7 if narrow else 10
    parts.extend(f'<line x1="{x(i):.1f}" x2="{x(i):.1f}" y1="{y(0):.1f}" y2="{y(0) + tick:.1f}" class="axis"/>'
                 for i in range(n + 1))
    cls = "narrow" if narrow else "wide"
    return (f'<svg viewBox="0 0 {width} {height}" class="{cls}" role="img" aria-label="Stacked area burndown chart">'
            + "".join(parts) + "</svg>")


def board_card(rows, people):
    """Private kanban board: one column per state, one compact line per item (title and who on hover).
    Removed items leave the board; the Scope changes card lists them with their reasons."""
    columns = [("open", "Not started"), ("in_progress", "In progress"), ("review", "In review"), ("done", "Done")]
    html = {}
    for state, label in columns:
        # Optional work appears only once someone has started it, marked, and outside the column's totals.
        group = sorted((r for r in rows if r["state"] == state
                        or (r["state"] == "optional" and state != "open" and r.get("activity") == state)),
                       key=lambda r: (r["state"] == "optional", -r["days"], r.get("ref", "")))
        committed = [r for r in group if r["state"] != "optional"]
        cards = []
        for r in group:
            title = r["gh"].get("title") or r.get("title", "")
            names = who(r, people)
            if "ref" in r:
                repo, number = split_ref(r["ref"])
                hover = esc(f"{repo.split('/')[-1]}#{number}: {title}" + (f" ({names})" if names else ""))
                item = f'<a class="t" href="https://github.com/{repo}/issues/{number}" title="{hover}">{esc(title)}</a>'
            else:
                hover = esc(title + (f" ({names})" if names else ""))
                item = f'<span class="t" title="{hover}">{esc(title.split(":")[0])}</span>'
            days = (f'<span class="d prov" title="provisional estimate">{r["days"]}</span>' if r.get("provisional")
                    else f'<span class="d">{r["days"]}</span>')
            # A PR link on active cards: one click to where the work is. Dashed when it's a draft.
            prs = ""
            if state in ("in_progress", "review"):
                for pr in r["gh"].get("open_prs", []):
                    prepo, pnum = split_ref(pr["pr"])
                    who_pr = people.get(pr["author"], pr["author"])
                    tip = esc(f"{'Draft PR' if pr['draft'] else 'PR'} {prepo.split('/')[-1]}#{pnum} by {who_pr}"
                              + ("" if pr["draft"] else ", ready for review"))
                    prs += (f'<a class="pr{" draft" if pr["draft"] else ""}" '
                            f'href="https://github.com/{prepo}/pull/{pnum}" title="{tip}">PR</a>')
            opt = ('<span class="opt" title="Optional: not part of the 4.0 commitment until it\'s finished">optional</span>'
                   if r["state"] == "optional" else "")
            cards.append(f'<li>{item}<span class="r">{opt}{prs}{days}</span></li>')
        body = "".join(cards) or '<li class="empty">None</li>'
        html[state] = (f'<div class="col {state}"><h3>{label} <span class="count">{len(committed)} · '
                       f'{sum(r["days"] for r in committed)} days</span></h3><ul>{body}</ul></div>')
    # Stacks: the active columns sit side by side when wide and one above the other at medium widths.
    stacks = (f'<div class="stack open">{html["open"]}</div>'
              f'<div class="stack active">{html["in_progress"]}{html["review"]}</div>'
              f'<div class="stack closed">{html["done"]}</div>')
    return (f'<section class="card board"><h2>Status</h2>'
            f'<div class="columns">{stacks}</div></section>')


WARNING_REF = re.compile(r"([\w.-]+/[\w.-]+)(?:#(\d+)| milestone\b)")


def warning_html(text):
    """A warning as HTML: issue references link to the issue, "owner/repo milestone" to the repo's
    milestones, so each can be fixed in one click on GitHub."""
    out, pos = [], 0
    for m in WARNING_REF.finditer(text):
        out.append(esc(text[pos:m.start()]))
        repo, number = m.group(1), m.group(2)
        url = f"https://github.com/{repo}/issues/{number}" if number else f"https://github.com/{repo}/milestones"
        out.append(f'<a href="{url}">{esc(m.group(0))}</a>')
        pos = m.end()
    out.append(esc(text[pos:]))
    if getattr(text, "url", None):
        out.append(f' <a href="{esc(text.url)}">Open in the project</a>')
    return "".join(out)


def maintenance_card(warnings, page_repo):
    """Team view only: what needs attention (each linked to where it's fixed), and how to refresh the page."""
    if warnings:
        body = ("<p>Each link opens the place on GitHub where it's fixed.</p><ul class=\"attention\">"
                + "".join(f"<li>{warning_html(w)}</li>" for w in warnings) + "</ul>")
    else:
        body = "<p>Nothing needs attention.</p>"
    workflow = f"https://github.com/{page_repo}/actions/workflows/publish.yml"
    return (f'<section class="card maintenance" id="maintenance"><h2>Maintenance</h2>{body}'
            f'<p class="note">The page refreshes every hour. To refresh it now, open '
            f'<a href="{workflow}">the publish workflow</a> and choose Run workflow (needs write access to '
            f'{esc(page_repo)}); the new page appears a minute or two later.</p>'
            f'<p class="note">This browser remembers the team view. <a href="#public">Switch to the public view</a>.</p>'
            f'</section>')


def scope_card(rows, baseline):
    changes = []
    for r in rows:
        if r.get("added"):
            changes.append((r["added"], f"+{r['days']}", r, r.get("reason", "")))
        if r.get("removed"):
            changes.append((r["removed"]["date"], f"−{r['days']}", r, r["removed"].get("reason", "")))
    changes.sort(key=lambda c: c[0])
    if changes:
        items = "".join(
            f'<tr><td class="num">{days}</td><td>{issue_link(r["ref"]) if "ref" in r else esc(r.get("title", ""))}'
            f'<div class="title">{esc(reason)}</div></td><td class="num">{date.fromisoformat(when):%d %b}</td></tr>'
            for when, days, r, reason in changes)
        table = (f'<table><thead><tr><th class="num">Days</th><th>Change</th><th>When</th></tr></thead>'
                 f'<tbody>{items}</tbody></table>')
    else:
        table = "<p>No changes since the baseline.</p>"
    return (f'<section class="card"><h2>Scope changes</h2><p>The baseline is {baseline} days. Changes since '
            f'then:</p>{table}</section>')


def updated_text(when):
    """The header's freshness line: the Pacific date and time (most of the team reads it as "today"),
    with UTC for everyone else."""
    local = when.astimezone(PACIFIC)
    return f"Updated {local:%a %d %b %Y, %H:%M} Pacific ({when.astimezone(timezone.utc):%H:%M} UTC)"


def write_page(path, rows, baseline, bars, warnings, today, workload, logo_path):
    """The full private page: header, public headline figures and burndown with its explanation, private cards, footer."""
    import base64
    people = workload.get("people", {})
    last = bars[-1]
    logo = base64.b64encode(logo_path.read_bytes()).decode("ascii")
    engine = base64.b64encode((HERE / "engine-team.png").read_bytes()).decode("ascii")
    left_pct, done_pct, net_pct, sums = tile_figures(last, baseline)
    tiles = [
        # Each term ("+ 12% added") stays on one line, so the sum wraps only between terms.
        (f"{left_pct}%", "work left", re.sub(r"([+−]) (\d+%) (\w+)", r"\1&nbsp;\2&nbsp;\3", sums)),
        (f"{done_pct}%", "work done", "of the original plan plus added work"),
        (f"{net_pct:+}%" if net_pct else "0%", "scope change", "net work added since the start, as a share of the original plan"),
    ]
    tile_html = "".join(f'<div class="tile"><div class="main"><div class="figure">{v}</div>'
                        f'<div class="label">{k}</div></div><div class="explain">{e}</div></div>'
                        for v, k, e in tiles)
    check = ""
    if warnings:
        n = len(warnings)
        check = (f'<div class="check team-only">{n} item{"s" if n > 1 else ""} need{"" if n > 1 else "s"} '
                 f'attention: see <a href="#maintenance">Maintenance</a>.</div>')
    # Legend entries only for what actually appears on the chart.
    proj = projection(bars, date.fromisoformat(workload["work_start"]), today)
    if proj:
        beta = workload.get("beta", {})
        released = date.fromisoformat(beta["released"]) if beta.get("released") else None
        proj.update(release_positions(bars, proj, date.fromisoformat(workload["baseline_date"]), released),
                    beta_name=beta.get("name", "beta.6"), beta_date=released)
    legend = '<span style="background:var(--orig)"></span>Original work left'
    if any(b["added_left"] for b in bars):
        legend += '<span style="background:var(--added)"></span>Added work left'
    if proj:
        legend += (f'<i class="fc"><span style="border-top:2px dashed var(--scope);width:16px;height:0;vertical-align:4px"></span>'
                   + (f'Forecast at the average rate before {proj["beta_name"]}' if proj.get("released")
                      else 'Forecast at the average rate so far') + '</i>')
    if last["removed"]:
        legend += '<span style="border-left:2px dashed var(--muted);width:0;height:12px"></span>Work removed from the plan'
    # Public part: the burndown with its explanation beside it (below it on narrow screens).
    # Two copies of the chart when there's a forecast: it stretches the axis, so it can't just be hidden.
    # The button switches between them (off by default).
    svgs = area_svg(bars, baseline) + area_svg(bars, baseline, narrow=True)
    button = ""
    if proj:
        svgs = (f'<div class="plain">{svgs}</div><div class="fc">{area_svg(bars, baseline, proj=proj)}'
                f'{area_svg(bars, baseline, narrow=True, proj=proj)}</div>')
        button = ' <button type="button" id="fcbtn" class="toggle forecast-only" aria-pressed="false">Show forecast</button>'
    chart = (f'<section class="card burndown" id="burndown"><h2>4.0 Work Remaining{button}</h2><div class="split"><div class="figure-area">'
             f'{svgs}'
             f'<p class="legend">{legend}</p>'
             f'</div><div class="explanation">{static_text("burndown")}</div></div></section>')
    # Private part. Main column: status (which grows when its groups open). Side column: forecast and
    # scope changes, stacked on their own so they never get pushed down by the status card.
    cards = board_card(rows, people) + scope_card(rows, baseline) + maintenance_card(warnings, workload["page_repo"])
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>NUnit Engine 4.0 Progress</title>
<style>
:root {{ --bg:#f6f8fa; --card:#ffffff; --fg:#1f2328; --muted:#59636e; --line:#d8dee4; --grid:#d8dee4;
  --bar:#2f6fbf; --partial:#8fb3e0; --scope:#d1242f; --accent:#2f6fbf; --orig:#2f6fbf; --added:#e08a2e; --warn-bg:#fff8c5; --warn:#9a6700; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#010409; --card:#0d1117; --fg:#e6edf3; --muted:#9198a1;
  --line:#30363d; --grid:#30363d; --bar:#4c8ed9; --partial:#2a4f7a; --scope:#f85149; --accent:#4c8ed9; --orig:#4c8ed9; --added:#f0a048;
  --warn-bg:#3b2e00; --warn:#d29922; }} }}
* {{ box-sizing:border-box; }}
body {{ background:var(--bg); color:var(--fg); font:15px/1.5 system-ui, sans-serif; margin:0; }}
.wrap {{ max-width:1200px; margin:0 auto; padding:0 16px; }}
header {{ background:var(--card); border-bottom:1px solid var(--line); }}
header .wrap {{ display:flex; flex-wrap:wrap; align-items:center; gap:4px 14px; padding-top:12px; padding-bottom:12px; }}
header img {{ width:72px; height:72px; }}
header img.engine {{ width:72px; height:72px; border-radius:6px; border:1px solid var(--line); }}
header .titles {{ flex:1; min-width:0; }} header h1 {{ font-size:22px; margin:0; }}
header .updated {{ color:var(--muted); font-size:13px; }}
@media (max-width: 480px) {{ header h1 {{ font-size:18px; }} .figure {{ font-size:26px; }} }}
svg.narrow {{ display:none; }} @media (max-width: 560px) {{ svg.wide {{ display:none; }} svg.narrow {{ display:block; }} }}
.tiles {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(100px, 1fr)); gap:12px; max-width:calc(3 * 280px + 2 * 12px); margin:20px 0 16px; }}
@media (max-width: 480px) {{ .tiles {{ grid-template-columns:1fr 1fr; }} }}
.tile {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:12px 16px; }}
.figure {{ font-size:32px; font-weight:650; line-height:1.1; }}
.tile:first-child .figure {{ color:var(--accent); }}
.label {{ color:var(--muted); font-size:13px; }}
.burndown {{ margin-bottom:20px; }}
.split {{ display:grid; gap:12px 24px; grid-template-columns:minmax(0, 2fr) minmax(240px, 1fr); align-items:start; }}
@media (max-width: 1120px) {{ .split {{ grid-template-columns:minmax(0, 1fr); }} .split > div {{ max-width:780px; }} }}
.burndown:not(.show-forecast) .fc, .burndown.show-forecast .plain {{ display:none; }}
.legend i {{ font-style:normal; }}
html:not(.view-team) .team-only, html:not(.view-forecast) .forecast-only {{ display:none; }}
.toggle {{ font:inherit; font-size:12px; font-weight:600; color:var(--scope); background:var(--card); border:1px solid var(--scope);
  border-radius:4px; padding:1px 8px; margin-left:8px; vertical-align:2px; cursor:pointer; }}
.toggle[aria-pressed="true"] {{ color:var(--card); background:var(--scope); }}
.explanation {{ color:var(--muted); }} .explanation p {{ margin:0 0 10px; }}
.check {{ background:var(--warn-bg); color:var(--warn); border-radius:8px; padding:8px 16px; margin-bottom:16px; }}
.check a {{ color:inherit; text-decoration:underline; }}
.attention {{ margin:4px 0 8px; padding-left:20px; font-size:14px; }} .attention li {{ margin-bottom:4px; }}
.cards {{ display:grid; gap:16px; align-items:start; grid-template-columns:minmax(0, 1fr) minmax(0, 1fr); }}
.cards > .board {{ grid-column:1 / -1; }}
/* Board: four columns when wide. At medium widths In review goes under In progress (three columns);
   on phones everything is one column, active work first. Removed, when present, goes under Done. */
.columns {{ display:grid; gap:12px; align-items:start; grid-template-columns:repeat(4, minmax(0, 1fr)); }}
.stack {{ display:grid; gap:12px; min-width:0; grid-template-columns:minmax(0, 1fr); }} .col {{ min-width:0; }} .stack.active {{ display:contents; }}
@media (max-width: 860px) {{ .columns {{ grid-template-columns:repeat(3, minmax(0, 1fr)); }}
  .stack.active {{ display:grid; }} }}
@media (max-width: 560px) {{ .columns {{ grid-template-columns:minmax(0, 1fr); }}
  .stack.active {{ order:-1; }} }}
.col h3 {{ margin:0 0 6px; font-size:14px; border-bottom:2px solid var(--line); padding-bottom:4px; }}
.col ul {{ list-style:none; margin:0; padding:0; }}
.col li {{ display:flex; justify-content:space-between; gap:8px; padding:3px 8px; margin:0 0 4px;
  border:1px solid var(--line); border-radius:6px; font-size:13px; background:var(--bg); }}
.col li.empty {{ color:var(--muted); border-style:dashed; background:none; }}
.col li .t {{ min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
.col li .d {{ color:var(--muted); white-space:nowrap; }}
.col li .r {{ display:flex; gap:6px; align-items:center; flex:none; }}
.col li .pr {{ font-size:11px; font-weight:600; line-height:1.3; padding:0 4px; border:1px solid currentColor;
  border-radius:3px; text-decoration:none; }} .col li .pr.draft {{ border-style:dashed; }} .col .prov {{ font-style:italic; text-decoration:underline dotted; }}
.col li .opt {{ color:var(--muted); font-size:11px; border:1px dashed var(--line); border-radius:3px; padding:0 4px; }}
@media (max-width: 860px) {{ .cards {{ grid-template-columns:minmax(0, 1fr); }} }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:12px 16px; min-width:0; }}
.card h2 {{ font-size:16px; margin:0 0 8px; }}
.card p {{ margin:4px 0 8px; }}
.note {{ color:var(--muted); font-size:13px; }}
table {{ width:100%; border-collapse:collapse; font-size:14px; }}
th, td {{ text-align:left; padding:5px 6px; border-bottom:1px solid var(--line); vertical-align:top; }}
th {{ color:var(--muted); font-weight:600; font-size:13px; }}
.num {{ text-align:right; white-space:nowrap; }}
td .title {{ color:var(--muted); font-size:13px; }}
.tag {{ font-size:11px; border:1px solid var(--line); border-radius:4px; padding:0 4px; margin-left:4px; }}
a {{ color:var(--accent); text-decoration:none; }} a:hover {{ text-decoration:underline; }}
details {{ border-top:1px solid var(--line); padding:6px 0; }}
details:first-of-type {{ border-top:none; }}
summary {{ cursor:pointer; font-weight:600; }}
.count {{ color:var(--muted); font-weight:400; font-size:13px; margin-left:6px; }}
svg {{ width:100%; height:auto; display:block; }}
.grid {{ stroke:var(--grid); }} .axis {{ stroke:var(--fg); stroke-width:1.5; }}
.tick {{ fill:var(--muted); font-size:12px; }} .value {{ fill:var(--fg); font-size:12px; font-weight:600; }}
.bar {{ fill:var(--bar); }} .bar.partial {{ fill:var(--partial); }}
.orig {{ stroke:var(--scope); stroke-width:2; stroke-dasharray:6 4; }} .orig-label {{ fill:var(--scope); font-size:12px; }}
.a-orig {{ fill:var(--orig); fill-opacity:.8; }} .a-added {{ fill:var(--added); fill-opacity:.9; }}
.edge {{ fill:none; stroke:var(--fg); stroke-width:1.5; }} .dot {{ fill:var(--fg); }}
.forecast {{ stroke:var(--scope); stroke-width:2; stroke-dasharray:7 5; }}
.callout {{ stroke:var(--scope); stroke-width:1; }}
.callout-box {{ fill:var(--card); stroke:var(--scope); stroke-width:1; }}
.release-dot {{ fill:var(--scope); }}
.release-label {{ fill:var(--scope); font-size:12px; font-weight:600; }}
.assume {{ fill:var(--muted); }} .assume.warn {{ fill:var(--scope); }}
.marker {{ stroke:var(--muted); stroke-width:1.5; stroke-dasharray:4 3; }} .marker-label {{ fill:var(--muted); font-size:12px; }}
.tile {{ display:flex; flex-wrap:wrap; align-items:center; gap:4px 14px; }}
.tile .main {{ flex:0 0 auto; }}
.explain {{ flex:1 1 110px; color:var(--muted); font-size:12px; line-height:1.3; }}
.card h3 {{ font-size:14px; margin:12px 0 4px; }}
.legend {{ font-size:13px; color:var(--muted); }}
.legend span {{ display:inline-block; width:12px; height:12px; margin:0 6px 0 14px; vertical-align:-1px; }}
.legend > span:first-child {{ margin-left:0; }}
@media (min-width: 1280px) {{ .wrap {{ max-width:1600px; }} body {{ font-size:16px; }} header h1 {{ font-size:26px; }} .figure {{ font-size:38px; }} .card h2 {{ font-size:18px; }} table {{ font-size:15px; }} header img, header img.engine {{ width:96px; height:96px; }} }}
footer {{ color:var(--muted); font-size:13px; border-top:1px solid var(--line); margin-top:28px; padding:12px 0 24px; }}
</style></head><body>
<header><div class="wrap"><img alt="NUnit" src="data:image/png;base64,{logo}">
<div class="titles"><h1>NUnit Engine 4.0 Progress</h1><div class="updated">{updated_text(datetime.now(timezone.utc))}</div></div>
<img class="engine" alt="Engine Team" title="NUnit Engine Team" src="data:image/png;base64,{engine}"></div></header>
<main class="wrap">
<div class="tiles">{tile_html}</div>
{chart}
{check}
<div class="cards team-only">{cards}</div>
</main>
<footer><div class="wrap">{static_text("footer")}</div></footer>
<script>/* Views by URL fragment: #forecast shows the forecast button; #team shows that too, plus the board,
   the scope card and the maintenance card. That keeps them out of casual view; it is not a secret (all of
   it can be found on GitHub). The browser remembers the last view asked for (localStorage), so the plain
   URL opens in it next time; #public forgets it. */
(function () {{ var b = document.getElementById("fcbtn"), c = document.getElementById("burndown"), KEY = "nunit-v4-view";
  // The view asked for by the fragment, else the one remembered. Other fragments (#maintenance) keep the view.
  function view() {{ var h = location.hash;
    try {{ if (h === "#team" || h === "#forecast") localStorage.setItem(KEY, h);
      else if (h === "#public") localStorage.removeItem(KEY);
      return localStorage.getItem(KEY) || ""; }} catch (e) {{ return h; }} }}
  function reveal() {{ var v = view(), team = v === "#team", forecast = team || v === "#forecast";
    document.documentElement.classList.toggle("view-team", team);
    document.documentElement.classList.toggle("view-forecast", forecast);
    if (!forecast && b) {{ c.classList.remove("show-forecast"); b.setAttribute("aria-pressed", false); b.textContent = "Show forecast"; }} }}
  reveal(); window.addEventListener("hashchange", reveal);
  if (b) b.addEventListener("click", function () {{ var on = c.classList.toggle("show-forecast");
    b.setAttribute("aria-pressed", on); b.textContent = on ? "Hide forecast" : "Show forecast"; }}); }})();</script>
</body></html>
"""
    path.write_text(html, encoding="utf-8")


def who(row, people):
    """Names of the people doing or having done an item, for the Who column."""
    name = lambda login: people.get(login, login)
    state = row.get("activity") if row["state"] == "optional" else row["state"]
    if state in ("in_progress", "review"):
        logins = dict.fromkeys([p["author"] for p in row["gh"].get("open_prs", [])] + row["gh"].get("assignees", []))
    elif state == "done":
        closer = row["gh"].get("closed_by") or {}
        logins = [closer["login"]] if closer.get("login") else []
    else:
        logins = []
    names = [name(login) for login in logins]
    if not names and row.get("who"):
        names = [row["who"]]
    return ", ".join(names)


def write_markdown(path, rows, baseline, bars, warnings, today, people):
    last = bars[-1]
    order = {"review": 0, "in_progress": 1, "open": 2, "done": 3, "removed": 4, "optional": 5}
    lines = [
        "# NUnit 4.0 status",
        "",
        f"Updated {today:%a %d %b %Y}. Baseline {baseline} days; {last['burned']} done, "
        f"{last['added']} added, {last['removed']} removed; **{last['remaining']} left**.",
        "",
    ]
    if warnings:
        lines += ["**Needs attention:**", ""] + [f"- {w}" for w in warnings] + [""]
    names = {"review": "In review (PR open)", "in_progress": "In progress (draft PR)", "open": "Not started",
             "done": "Done", "removed": "Removed", "optional": "Optional (not committed)"}
    for state in sorted(names, key=order.get):
        group = [r for r in rows if r["state"] == state]
        if not group:
            continue
        days = sum(r["days"] for r in group)
        show_who = state in ("review", "in_progress", "done")
        header = "| Item | Days | Who | Notes |\n|---|---|---|---|" if show_who else "| Item | Days | Notes |\n|---|---|---|"
        lines += [f"## {names[state]}: {len(group)} items, {days} days", "", header]
        for r in sorted(group, key=lambda r: (-r["days"], r.get("ref", ""))):
            title = r["gh"].get("title") or r.get("title", "")
            item = f"{r['ref']}: {title}" if "ref" in r else title
            notes = []
            if r.get("provisional"):
                notes.append("provisional")
            if r.get("added"):
                notes.append(f"added {r['added']}")
            if state == "done":
                notes.append(f"closed {r['when']}")
                pr = (r["gh"].get("closed_by") or {}).get("pr")
                if pr:
                    notes.append(f"by PR {pr}")
            if r["gh"].get("open_prs"):
                notes.append("PR " + ", ".join(p["pr"] for p in r["gh"]["open_prs"]))
            if r["gh"].get("assignees") and not show_who:
                notes.append("assigned to " + ", ".join(people.get(a, a) for a in r["gh"]["assignees"]))
            if r.get("note"):
                notes.append(r["note"])
            who_cell = f" {who(r, people)} |" if show_who else ""
            lines.append(f"| {item} | {r['days']} |{who_cell} {'; '.join(notes)} |")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main():
    settings = json.loads((HERE / "settings.json").read_text(encoding="utf-8"))
    today = datetime.now(PACIFIC).date()
    project_warnings = []
    no_days, undated = set(), []
    items = fetch_items(settings["project"], project_warnings, no_days, undated)
    view_url = project_url(settings["project"])
    check_estimates(items, project_warnings, view_url)
    workload = {**settings, "items": items}
    status = fetch_status(workload["items"] + undated)
    project_warnings += check_undated(undated, status)
    plan = json.loads((HERE / "baseline.json").read_text(encoding="utf-8"))
    project_warnings += check_baseline(items, plan, no_days, view_url, optional_refs(items, status))
    (HERE / "status.json").write_text(json.dumps({"fetched": str(today), "issues": status}, indent=2),
                                      encoding="utf-8")
    rows, baseline, bars, warnings = compute(workload, status, today)
    config = settings.get("milestones", {})
    warnings = project_warnings + warnings + check_milestones(
        items, status, fetch_milestones(config), config, date.fromisoformat(settings["baseline_date"]), view_url)
    write_markdown(HERE / "status.md", rows, baseline, bars, warnings, today, workload.get("people", {}))
    write_page(HERE / "progress.html", rows, baseline, bars, warnings, today, workload, HERE / "nunit_256.png")
    last = bars[-1]
    print(f"Baseline {baseline}; done {last['burned']}, added {last['added']}, "
          f"removed {last['removed']}; left {last['remaining']}")
    for w in warnings:
        print("CHECK:", w)


if __name__ == "__main__":
    sys.exit(main())
