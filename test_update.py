"""Tests for the milestone checks in update.py. Run with:  python -m unittest"""

import unittest
from datetime import date, datetime, timezone

from update import check_milestones, updated_text, warning_html

CONFIG = {
    "scope": {"nunit/console": ["4.0.0-beta.6"], "nunit/loader": ["4.0"]},
    "also_checked": {"nunit/console": ["4.0.0"]},
    "no_milestone": ["nunit/console#7"],
}
BASELINE = date(2026, 12, 1)


def issue(number, state="OPEN", reason=None, closed=None, labels=()):
    return {"number": number, "title": f"Issue {number}", "state": state, "stateReason": reason,
            "closedAt": closed, "labels": [{"name": n} for n in labels]}


def milestones(console_beta=(), console_final=(), loader=(), open_titles=None):
    return {
        "open": open_titles or {"nunit/console": ["4.0.0-beta.6", "4.0.0"], "nunit/loader": ["4.0.0"]},
        "issues": {"nunit/console": {"4.0.0-beta.6": list(console_beta), "4.0.0": list(console_final)},
                   "nunit/loader": {"4.0": list(loader)}},
    }


def check(items=(), status=None, data=None):
    return check_milestones(list(items), status or {}, data or milestones(), CONFIG, BASELINE)


class InScopeButNotInProject(unittest.TestCase):
    def test_open_issue_missing_from_project_is_flagged(self):
        warnings = check(data=milestones(console_beta=[issue(1)]))
        self.assertEqual(len(warnings), 1)
        self.assertIn("nunit/console#1", warnings[0])
        self.assertIn("not in the project", warnings[0])

    def test_issue_in_project_is_not_flagged(self):
        items = [{"ref": "nunit/console#1", "days": 2}]
        status = {"nunit/console#1": {"milestone": "4.0.0-beta.6"}}
        self.assertEqual(check(items, status, milestones(console_beta=[issue(1)])), [])

    def test_issue_closed_before_the_baseline_is_ignored(self):
        old = issue(1, "CLOSED", "COMPLETED", "2026-11-20T10:00:00Z")
        self.assertEqual(check(data=milestones(console_beta=[old])), [])

    def test_issue_closed_after_the_baseline_is_flagged(self):
        recent = issue(1, "CLOSED", "COMPLETED", "2026-12-04T10:00:00Z")
        self.assertEqual(len(check(data=milestones(console_beta=[recent]))), 1)

    def test_also_checked_milestone_is_not_scope(self):
        self.assertEqual(check(data=milestones(console_final=[issue(1)])), [])


class ProjectItemOutsideScope(unittest.TestCase):
    def test_item_moved_to_another_milestone_is_flagged(self):
        items = [{"ref": "nunit/console#2", "days": 1}]
        warnings = check(items, {"nunit/console#2": {"milestone": "4.1.0"}})
        self.assertEqual(len(warnings), 1)
        self.assertIn("nunit/console#2", warnings[0])
        self.assertIn("4.1.0", warnings[0])

    def test_item_with_no_milestone_is_flagged(self):
        items = [{"ref": "nunit/console#2", "days": 1}]
        warnings = check(items, {"nunit/console#2": {"milestone": None}})
        self.assertEqual(len(warnings), 1)
        self.assertIn("no milestone", warnings[0])

    def test_listed_exception_with_no_milestone_is_not_flagged(self):
        items = [{"ref": "nunit/console#7", "days": 0}]
        self.assertEqual(check(items, {"nunit/console#7": {"milestone": None}}), [])

    def test_removed_item_is_not_flagged(self):
        items = [{"ref": "nunit/console#2", "days": 1, "removed": {"date": "2026-12-04", "reason": "4.1"}}]
        self.assertEqual(check(items, {"nunit/console#2": {"milestone": "4.1.0"}}), [])

    def test_item_without_an_issue_is_not_flagged(self):
        self.assertEqual(check([{"title": "Housekeeping", "days": 2}]), [])


class ClosedWithoutAction(unittest.TestCase):
    def test_not_planned_is_flagged_once(self):
        warnings = check(data=milestones(console_beta=[issue(3, "CLOSED", "NOT_PLANNED", "2026-12-04T10:00:00Z")]))
        self.assertEqual(len(warnings), 1)
        self.assertIn("nunit/console#3", warnings[0])
        self.assertIn("move it out", warnings[0])

    def test_duplicate_is_flagged(self):
        old = issue(3, "CLOSED", "DUPLICATE", "2025-01-01T10:00:00Z")
        self.assertEqual(len(check(data=milestones(console_beta=[old]))), 1)

    def test_wont_fix_label_on_completed_issue_is_flagged(self):
        old = issue(3, "CLOSED", "COMPLETED", "2024-01-01T10:00:00Z", labels=["Bug", "Won't Fix"])
        warnings = check(data=milestones(console_final=[old]))
        self.assertEqual(len(warnings), 1)
        self.assertIn("Won't Fix", warnings[0])

    def test_completed_issue_is_not_flagged(self):
        old = issue(3, "CLOSED", "COMPLETED", "2024-01-01T10:00:00Z", labels=["Bug"])
        self.assertEqual(check(data=milestones(console_final=[old])), [])


class TwoPartVersion(unittest.TestCase):
    def test_two_part_version_milestone_is_flagged(self):
        data = milestones(open_titles={"nunit/console": ["4.0.0-beta.6"], "nunit/loader": ["4.0"]})
        warnings = check(data=data)
        self.assertEqual(len(warnings), 1)
        self.assertIn("nunit/loader", warnings[0])
        self.assertIn("'4.0'", warnings[0])

    def test_two_part_prerelease_is_flagged(self):
        data = milestones(open_titles={"nunit/console": ["4.1-beta.1"], "nunit/loader": []})
        self.assertEqual(len(check(data=data)), 1)

    def test_names_that_are_not_versions_are_ignored(self):
        data = milestones(open_titles={"nunit/console": ["4.0-Plus: Future Ideas", "4.0-Optional"],
                                       "nunit/loader": []})
        self.assertEqual(check(data=data), [])


class WarningLinks(unittest.TestCase):
    def test_issue_reference_links_to_the_issue(self):
        html = warning_html("nunit/nunit-console#760 was closed as not planned: move it out.")
        self.assertIn('<a href="https://github.com/nunit/nunit-console/issues/760">nunit/nunit-console#760</a>', html)

    def test_milestone_warning_links_to_the_repo_milestones(self):
        html = warning_html("nunit/vs-project-loader milestone '4.0' has a two-part version.")
        self.assertIn('<a href="https://github.com/nunit/vs-project-loader/milestones">nunit/vs-project-loader '
                      "milestone</a>", html)

    def test_other_text_is_escaped(self):
        html = warning_html("nunit/a#1 (Fix <b> & more) is new.")
        self.assertIn("Fix &lt;b&gt; &amp; more", html)


class UpdatedText(unittest.TestCase):
    def test_shows_pacific_date_and_time_with_utc(self):
        when = datetime(2026, 12, 6, 17, 17, tzinfo=timezone.utc)
        self.assertEqual(updated_text(when), "Updated Sun 06 Dec 2026, 09:17 Pacific (17:17 UTC)")

    def test_uses_the_pacific_date_when_utc_is_already_tomorrow(self):
        when = datetime(2026, 12, 7, 3, 17, tzinfo=timezone.utc)
        self.assertEqual(updated_text(when), "Updated Sun 06 Dec 2026, 19:17 Pacific (03:17 UTC)")


if __name__ == "__main__":
    unittest.main()
