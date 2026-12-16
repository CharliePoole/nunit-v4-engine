"""A page showing every warning the checks can give, for reviewing what the team view shows.

Usage (from this folder):  python examples.py
Writes examples.html (not published) and prints the warnings. The data is made up, and nothing is
read from GitHub: the checks run on it through the same code that update.py uses.
"""

import json
import tempfile
from datetime import date
from pathlib import Path

import update as u

HERE = Path(__file__).resolve().parent
TODAY = date(2026, 12, 11)
FIELD_KIND = {"Days": "number", "Added": "date", "Removed": "date", "Done": "date", "Estimate": "name"}

SETTINGS = {
    "baseline_date": "2026-12-01", "work_start": "2026-12-02", "page_repo": "CharliePoole/nunit-v4-engine",
    "people": {"CharliePoole": "Charlie"},
    "project": {"owner": "CharliePoole", "number": 2, "view": 2},
    "milestones": {"ranges": {"nunit/nunit-console": {"from": "4.0.0-beta.6", "before": "4.0.0"},
                              "nunit/vs-project-loader": {"from": "4.0.0", "through": "4.0.0"}},
                   "no_milestone": []},
}

# The original plan. nunit-console#17 has left the project.
PLAN = {"days": 22, "items": {"nunit/nunit-console#10": 4, "nunit/nunit-console#11": 4, "nunit/nunit-console#12": 2,
                              "nunit/nunit-console#13": 2, "nunit/nunit-console#14": 3, "nunit/nunit-console#17": 5,
                              "Release housekeeping": 2}}

# The project. Each line is one item and the warnings it should cause.
PROJECT = [
    ("nunit/nunit-console#10", {"Days": 4}),                       # as planned (changed since the last run)
    ("nunit/nunit-console#11", {"Days": 6}),                       # Days differ from the plan
    ("nunit/nunit-console#12", {}),                                # no Days
    ("nunit/nunit-console#13", {"Days": 2, "Added": "2026-12-03", "Why added": "Example"}),  # planned, but Added
    ("nunit/nunit-console#14", {"Days": 3}),                       # closed as not planned, still in its milestone
    ("nunit/nunit-console#15", {"Days": 2, "Added": "2026-12-04"}),  # no milestone
    ("nunit/nunit-console#16", {"Days": 2, "Added": "2026-12-04"}),  # milestone not in the 4.0 list
    ("nunit/nunit.agent.core#25", {"Days": 4}),                    # new, with no Added date
    ("nunit/nunit-console#21", {"Days": 2}),                       # optional, finished: move it to the release
    ("Release housekeeping", {"Days": 2, "Estimate": "Provisional"}),
]

MILESTONE = {"nunit/nunit-console#15": None, "nunit/nunit-console#16": "4.1.0", "nunit/nunit-console#21": "4.0-Optional",
             "nunit/nunit.agent.core#25": "4.0.0-beta.8"}
CLOSED = {"nunit/nunit-console#14": ("NOT_PLANNED", "2026-12-05"), "nunit/nunit-console#21": ("COMPLETED", "2026-12-09")}

MILESTONE_ISSUES = {
    "open": {"nunit/nunit-console": ["4.0.0-beta.6"], "nunit/vs-project-loader": ["4.0"]},   # 4.0: two-part
    "issues": {
        "nunit/nunit-console": {"4.0.0-beta.6": [
            {"number": 10, "title": "Issue 10", "state": "OPEN", "stateReason": None, "closedAt": None, "labels": []},
            {"number": 14, "title": "Issue 14", "state": "CLOSED", "stateReason": "NOT_PLANNED",
             "closedAt": "2026-12-05T18:00:00Z", "labels": []},
            {"number": 18, "title": "In the milestone, not the project", "state": "OPEN", "stateReason": None,
             "closedAt": None, "labels": []},
            {"number": 19, "title": "Labelled won't fix", "state": "CLOSED", "stateReason": "COMPLETED",
             "closedAt": "2026-11-20T18:00:00Z", "labels": [{"name": "wontfix"}]}]},
        "nunit/vs-project-loader": {"4.0": []}},
}


def graphql_page():
    """PROJECT as the project query would return it."""
    nodes = []
    for n, (label, fields) in enumerate(PROJECT, start=101):
        if "#" in label:
            repo, number = label.split("#")
            content = {"__typename": "Issue", "repository": {"nameWithOwner": repo}, "number": int(number)}
        else:
            content = {"__typename": "DraftIssue", "title": label}
        values = [{"field": {"name": name}, FIELD_KIND.get(name, "text"): value} for name, value in fields.items()]
        nodes.append({"isArchived": False, "databaseId": n, "content": content, "fieldValues": {"nodes": values}})
    return {"data": {"user": {"projectV2": {"items": {"nodes": nodes, "pageInfo": {"hasNextPage": False}}}}}}


def status_of(items):
    status = {}
    for item in items:
        if "ref" not in item:
            continue
        reason, closed = CLOSED.get(item["ref"], (None, None))
        status[item["ref"]] = {"title": f"Example issue {item['ref'].split('#')[1]}",
                               "state": "CLOSED" if closed else "OPEN", "reason": reason, "closed": closed,
                               "closed_by": None, "milestone": MILESTONE.get(item["ref"], "4.0.0-beta.6"),
                               "assignees": [], "open_prs": []}
    return status


def main():
    u.gh_json = lambda args: graphql_page()          # fetch_items reads the made-up project
    warnings, no_days = [], set()
    items = u.fetch_items(SETTINGS["project"], warnings, no_days)
    view_url = u.project_url(SETTINGS["project"])
    # The one-off changes, against a made-up copy of the last run's estimates.
    with tempfile.TemporaryDirectory() as tmp:
        u.HERE = Path(tmp)
        # As saved by the last run, except: #10's Days were 3, #20 was there, agent.core#25 wasn't.
        keep = ("days", "provisional", "added", "removed", "done")
        last_run = {(i.get("ref") or i["title"]): {k: i[k] for k in keep if i.get(k) is not None} for i in items}
        last_run["nunit/nunit-console#10"] = {"days": 3}
        last_run["nunit/nunit-console#20"] = {"days": 1}
        del last_run["nunit/nunit.agent.core#25"]
        (u.HERE / "estimates.json").write_text(json.dumps(last_run), encoding="utf-8")
        u.check_estimates(items, warnings, view_url)
        u.HERE = HERE
    workload = {**SETTINGS, "items": items}
    status = status_of(items)
    warnings += u.check_baseline(items, PLAN, no_days, view_url, u.optional_refs(items, status))
    rows, baseline, bars, compute_warnings = u.compute(workload, status, TODAY)
    warnings += compute_warnings + u.check_milestones(
        items, status, MILESTONE_ISSUES, SETTINGS["milestones"], date.fromisoformat(SETTINGS["baseline_date"]), view_url)
    u.write_page(HERE / "examples.html", rows, baseline, bars, warnings, TODAY, workload, HERE / "nunit_256.png")
    for w in warnings:
        print("CHECK:", w)
    print(f"{len(warnings)} warnings; open examples.html#team to see them on the page.")


if __name__ == "__main__":
    main()
