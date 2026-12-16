"""A made-up future, for deciding how the page should handle the time after beta.6.

Usage (from this folder):  python scenario.py [YYYY-MM-DD]
Writes scenario.html (not published) as the page would look on the given day (default: the middle of
the feedback period). The data is made up, and nothing is read from GitHub: it runs through the same
code that update.py uses.

The story: the planned work and the work added so far are finished at about the current rate, and
beta.6 is released two days later. During the feedback period users report problems that need fixes
(added scope), and developers take on optional items, which aren't part of the 4.0 commitment.
"""

import sys
from datetime import date, timedelta
from pathlib import Path

import update as u

HERE = Path(__file__).resolve().parent
D = date.fromisoformat

SETTINGS = {
    "baseline_date": "2026-12-01", "work_start": "2026-12-02", "page_repo": "CharliePoole/nunit-v4-engine",
    "people": {"CharliePoole": "Charlie", "simoneb": "Simone", "oznetmaster": "Neil"},
    "beta": {"name": "beta.6", "released": "2026-12-29"},
}
WORK_COMPLETE = D("2026-12-27")     # the planned and added work is finished
BETA6 = D("2026-12-29")             # beta.6 released
DEFAULT_TODAY = D("2027-01-08")

# Before beta.6: the original plan (105 days) and the work added before beta.6 (21 days), finished
# steadily between the start of work and WORK_COMPLETE.
PLANNED = [6, 6, 6, 5, 5, 5, 5, 4, 4, 4, 4, 4, 4, 4, 3, 3, 3, 3, 3, 3, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 1, 1]
ADDED = [("2026-12-03", 4), ("2026-12-05", 6), ("2026-12-09", 4), ("2026-12-11", 4), ("2026-12-14", 3)]

# After beta.6. Each is (title, days, added, done, who, kind); added is when it was reported or taken
# on, and done None while it's open. Feedback fixes get an Added date. Optional items are in the
# 4.0-Optional milestone with no Added date (they aren't committed): the date here is only when the
# item appears in the scenario.
AFTER_BETA = [
    ("Feedback: agent fails to start on macOS", 2, "2026-12-31", "2027-01-04", "oznetmaster", "feedback"),
    ("Feedback: --where ignored with --explore", 3, "2027-01-02", "2027-01-07", "CharliePoole", "feedback"),
    ("Optional: report extension versions in the header", 3, "2027-01-02", "2027-01-06", "simoneb", "optional"),
    ("Optional: agent selection by runtime name", 5, "2027-01-04", None, "CharliePoole", "optional"),
    ("Feedback: crash loading a .NET 11 preview assembly", 4, "2027-01-05", None, "CharliePoole", "feedback"),
    ("Feedback: NUnit project files with relative paths", 2, "2027-01-07", None, None, "feedback"),
    ("Optional: nobody has started this one", 4, "2026-12-01", None, None, "optional"),
]


def items_and_status(today):
    items, status = [], {}
    pre = [(f"Planned item {n}", d, None) for n, d in enumerate(PLANNED, 1)]
    pre += [(f"Added item {n}", d, D(a)) for n, (a, d) in enumerate(ADDED, 1)]
    # Finish them in order, at a steady rate, so the last one is done on WORK_COMPLETE.
    total, span = sum(d for _, d, _ in pre), (WORK_COMPLETE - D(SETTINGS["work_start"])).days + 1
    pre.sort(key=lambda t: (t[2] or date.min))
    done_so_far = 0
    for n, (title, days, added) in enumerate(pre, 1):
        done_so_far += days
        finished = D(SETTINGS["work_start"]) + timedelta(days=round(done_so_far / total * span) - 1)
        if added and finished < added:
            finished = added
        items.append(item(n, title, days, added, finished, None, today, status))
    for n, (title, days, added, done, who, kind) in enumerate(AFTER_BETA, len(items) + 1):
        if D(added) <= today:
            optional = kind == "optional"
            items.append(item(n, title, days, None if optional else D(added), done and D(done), who, today, status,
                              "4.0-Optional" if optional else "4.0.0"))
    return items, status


def item(n, title, days, added, done, who, today, status, milestone="4.0.0-beta.6"):
    ref = f"nunit/scenario#{n}"
    closed = done if done and done <= today else None
    started = who and not closed
    status[ref] = {"title": title, "state": "CLOSED" if closed else "OPEN", "reason": "COMPLETED" if closed else None,
                   "closed": closed and str(closed), "closed_by": None, "milestone": milestone,
                   "assignees": [who] if started else [], "open_prs": []}
    entry = {"ref": ref, "days": days}
    if added:
        entry["added"] = str(added)
    return entry


def main():
    today = D(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_TODAY
    items, status = items_and_status(today)
    workload = {**SETTINGS, "items": items}
    rows, baseline, bars, warnings = u.compute(workload, status, today)
    u.write_page(HERE / "scenario.html", rows, baseline, bars, warnings, today, workload, HERE / "nunit_256.png")
    last = bars[-1]
    print(f"{today}: baseline {baseline}, burned {last['burned']}, added {last['added']}, left {last['remaining']}")
    proj = u.projection(bars, D(SETTINGS["work_start"]), today)
    if proj:
        released = BETA6 if BETA6 <= today else None
        pos = u.release_positions(bars, proj, D(SETTINGS["baseline_date"]), released)
        on = lambda x: D(SETTINGS["baseline_date"]) + timedelta(days=round((x - bars[0]["x"]) * 7))
        print(f"rate {pos['rate']:.2f}/day; work complete {on(pos['complete'])}, beta.6 {on(pos['beta'])}, "
              f"4.0 {on(pos['final'])}")
    for w in warnings:
        print("CHECK:", w)


if __name__ == "__main__":
    main()
