"""Tests for the milestone checks in update.py. Run with:  python -m unittest"""

import re
import unittest
from datetime import date, datetime, timezone

from update import (area_svg, ProjectFix, check_baseline, check_undated, fetch_items, is_optional, release_positions, fetch_milestones, milestone_role, version_key, estimate_changes, check_milestones, compute, project_url, tile_figures, projection,
                    updated_text, warning_html)

CONFIG = {
    "ranges": {"nunit/console": {"from": "4.0.0-beta.6", "before": "4.0.0"},
               "nunit/loader": {"from": "4.0.0", "through": "4.0.0"}},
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

    def test_release_milestone_is_not_scope(self):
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


class VersionOrder(unittest.TestCase):
    def test_beta_numbers_compare_as_numbers(self):
        self.assertLess(version_key("4.0.0-beta.7"), version_key("4.0.0-beta.100"))

    def test_final_comes_after_its_prereleases(self):
        self.assertLess(version_key("4.0.0-beta.102"), version_key("4.0.0"))
        self.assertLess(version_key("4.0.0"), version_key("4.0.1-beta.1"))

    def test_two_part_version_is_the_same_as_three(self):
        self.assertEqual(version_key("4.0"), version_key("4.0.0"))

    def test_names_that_are_not_versions_have_no_key(self):
        self.assertIsNone(version_key("4.0-Plus: Future Ideas"))
        self.assertIsNone(version_key("Backlog"))


class VersionRanges(unittest.TestCase):
    BEFORE = {"from": "4.0.0-beta.6", "before": "4.0.0"}
    THROUGH = {"from": "4.1.5", "through": "4.2.0"}

    def test_from_is_included(self):
        self.assertEqual(milestone_role("4.0.0-beta.6", self.BEFORE), "scope")

    def test_earlier_milestone_is_out(self):
        self.assertIsNone(milestone_role("4.0.0-beta.5", self.BEFORE))

    def test_betas_added_later_are_in(self):
        self.assertEqual(milestone_role("4.0.0-beta.9", self.BEFORE), "scope")

    def test_before_bound_is_the_release_milestone(self):
        self.assertEqual(milestone_role("4.0.0", self.BEFORE), "release")

    def test_later_release_is_out(self):
        self.assertIsNone(milestone_role("4.0.1", self.BEFORE))

    def test_through_bound_is_scope(self):
        self.assertEqual(milestone_role("4.2.0", self.THROUGH), "scope")
        self.assertEqual(milestone_role("4.1.6", self.THROUGH), "scope")
        self.assertIsNone(milestone_role("4.2.1", self.THROUGH))

    def test_names_that_are_not_versions_never_count(self):
        self.assertIsNone(milestone_role("4.0-Optional", self.BEFORE))

    def test_repo_without_a_range_counts_nothing(self):
        self.assertIsNone(milestone_role("4.0.0-beta.6", None))


class FetchByRange(unittest.TestCase):
    def test_reads_every_milestone_and_keeps_those_in_range(self):
        calls = []

        def fake(args):
            calls.append(args)
            if args[0] == "api":
                return [{"title": t, "state": s} for t, s in
                        [("4.0.0-beta.5", "closed"), ("4.0.0-beta.6", "closed"), ("4.0.0-beta.7", "open"),
                         ("4.0.0", "open"), ("4.1.0", "open"), ("4.0-Plus: Future Ideas", "open")]]
            return []

        import update
        saved, update.gh_json = update.gh_json, fake
        try:
            data = fetch_milestones({"ranges": {"nunit/console": {"from": "4.0.0-beta.6", "before": "4.0.0"}}})
        finally:
            update.gh_json = saved
        self.assertIn("state=all", calls[0][1])
        self.assertEqual(sorted(data["issues"]["nunit/console"]), ["4.0.0", "4.0.0-beta.6", "4.0.0-beta.7"])
        self.assertEqual(data["open"]["nunit/console"], ["4.0.0-beta.7", "4.0.0", "4.1.0", "4.0-Plus: Future Ideas"])


class RangesInTheChecks(unittest.TestCase):
    def test_item_in_a_later_beta_is_not_flagged(self):
        items = [{"ref": "nunit/console#2", "days": 1}]
        self.assertEqual(check(items, {"nunit/console#2": {"milestone": "4.0.0-beta.7"}}), [])

    def test_item_in_the_release_milestone_is_not_flagged(self):
        items = [{"ref": "nunit/console#2", "days": 1}]
        self.assertEqual(check(items, {"nunit/console#2": {"milestone": "4.0.0"}}), [])

    def test_item_in_an_earlier_beta_is_flagged(self):
        items = [{"ref": "nunit/console#2", "days": 1}]
        self.assertEqual(len(check(items, {"nunit/console#2": {"milestone": "4.0.0-beta.5"}})), 1)

    def test_item_outside_the_range_is_not_sent_to_settings(self):
        items = [{"ref": "nunit/console#2", "days": 1}]
        [w] = check(items, {"nunit/console#2": {"milestone": "4.1.0"}})
        self.assertNotIn("settings.json", w)
        self.assertIn("move it back into a 4.0 milestone", w)

    def test_repo_names_match_without_regard_to_case(self):
        items = [{"ref": "nunit/Console#2", "days": 1}]
        self.assertEqual(check(items, {"nunit/Console#2": {"milestone": "4.0.0-beta.7"}}), [])

    def test_item_in_a_repo_without_a_range_is_flagged(self):
        items = [{"ref": "nunit/other#2", "days": 1}]
        self.assertEqual(len(check(items, {"nunit/other#2": {"milestone": "4.0.0-beta.1"}})), 1)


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


WORKLOAD = {"baseline_date": "2026-12-01", "work_start": "2026-12-02",
            "items": [{"title": "Done on Thursday", "days": 4, "done": "2026-12-03"},
                      {"title": "Not started", "days": 6}]}


class ChartPositions(unittest.TestCase):
    def test_complete_weeks_are_drawn_at_their_ends(self):
        bars = compute(WORKLOAD, {}, date(2026, 12, 14))[2]
        self.assertEqual([b["x"] for b in bars[1:3]], [1, 2])

    def test_start_is_drawn_at_the_end_of_the_baseline_day(self):
        # Week 1 runs from Monday 30 Nov; the baseline is the end of Tuesday 1 Dec, 2 days in.
        bars = compute(WORKLOAD, {}, date(2026, 12, 7))[2]
        self.assertAlmostEqual(bars[0]["x"], 2 / 7)

    def test_forecast_continues_the_slope_so_far(self):
        # The forecast runs at the average rate since work began, so its slope on the chart matches
        # the straight line from Start to today's point.
        today = date(2026, 12, 7)
        bars = compute(WORKLOAD, {}, today)[2]
        proj = projection(bars, date(2026, 12, 2), today)
        start, last = bars[0], bars[-1]
        so_far = (start["remaining"] - last["remaining"]) / (last["x"] - start["x"])
        self.assertAlmostEqual(so_far, last["remaining"] / proj["weeks"])

    def test_current_week_is_drawn_at_today(self):
        # Monday 7 Dec is the first day of week 2 (weeks end on Sundays).
        bars = compute(WORKLOAD, {}, date(2026, 12, 7))[2]
        self.assertAlmostEqual(bars[-1]["x"], 1 + 1 / 7)

    def test_week_ending_today_is_drawn_at_its_end(self):
        bars = compute(WORKLOAD, {}, date(2026, 12, 6))[2]
        self.assertEqual(bars[-1]["x"], 1)


class Forecast(unittest.TestCase):
    def test_rate_counts_calendar_days_including_weekends(self):
        today = date(2026, 12, 7)
        bars = compute(WORKLOAD, {}, today)[2]
        proj = projection(bars, date(2026, 12, 2), today)
        self.assertEqual(proj["elapsed"], 6)                      # Wed 2 to Mon 7 Dec, weekend included
        self.assertAlmostEqual(proj["weeks"], 6 / (4 / 6 * 7))     # 6 days left at 4 done in 6 days
        self.assertAlmostEqual(proj["x"], 1 + 1 / 7)               # starts from today's point


class Tiles(unittest.TestCase):
    def test_work_left_shows_the_sum(self):
        last = {"remaining": 83, "burned": 35, "added": 13, "removed": 0}
        left, done, net, sums = tile_figures(last, 105)
        self.assertEqual((left, done, net), (79, 33, 12))
        self.assertEqual(sums, "of the original plan: 100% + 12% added − 33% done")

    def test_sum_holds_despite_rounding(self):
        # 1/3 rounds down three times over: done is derived so the sum still comes out exactly.
        last = {"remaining": 200, "burned": 101, "added": 1, "removed": 0}
        left, done, net, _ = tile_figures(last, 300)
        self.assertEqual(100 + net - done, left)

    def test_net_removal_is_shown_as_removed(self):
        last = {"remaining": 40, "burned": 50, "added": 0, "removed": 10}
        self.assertEqual(tile_figures(last, 100)[3], "of the original plan: 100% − 10% removed − 50% done")

    def test_no_scope_change_is_left_out(self):
        last = {"remaining": 60, "burned": 40, "added": 0, "removed": 0}
        self.assertEqual(tile_figures(last, 100)[3], "of the original plan: 100% − 40% done")


def status_for(ref, milestone, state="OPEN", closed=None, reason=None):
    return {ref: {"state": state, "reason": reason, "closed": closed, "milestone": milestone,
                  "open_prs": [], "assignees": [], "title": ref}}


OPTIONAL_WORKLOAD = {"baseline_date": "2026-12-01", "work_start": "2026-12-02",
                     "items": [{"title": "Planned", "days": 10},
                               {"ref": "nunit/console#40", "days": 3}]}


class OptionalItems(unittest.TestCase):
    """Items in a milestone whose name ends in -Optional, with no Added date: outside the 4.0
    commitment until they're finished (then added and burned on the same day) or committed (Added)."""

    def test_names_ending_in_optional(self):
        self.assertTrue(is_optional("4.0-Optional"))
        self.assertTrue(is_optional("4.1-optional"))
        self.assertFalse(is_optional("4.0.0"))
        self.assertFalse(is_optional(None))

    def test_open_optional_item_is_left_out_of_the_chart(self):
        status = status_for("nunit/console#40", "4.0-Optional")
        rows, baseline, bars, warnings = compute(OPTIONAL_WORKLOAD, status, date(2026, 12, 10))
        self.assertEqual(baseline, 10)
        self.assertEqual((bars[-1]["added"], bars[-1]["remaining"]), (0, 10))
        self.assertEqual([r["state"] for r in rows if r.get("ref")], ["optional"])

    def test_finished_optional_item_is_added_and_burned_on_the_day_it_closed(self):
        status = status_for("nunit/console#40", "4.0-Optional", "CLOSED", "2026-12-08", "COMPLETED")
        rows, baseline, bars, _ = compute(OPTIONAL_WORKLOAD, status, date(2026, 12, 10))
        self.assertEqual(baseline, 10)
        last = bars[-1]
        self.assertEqual((last["added"], last["burned"], last["remaining"]), (3, 3, 10))
        self.assertEqual(bars[1]["added"], 0)          # week 1 ended 6 Dec, before it closed

    def test_optional_item_closed_without_action_is_dropped_quietly(self):
        status = status_for("nunit/console#40", "4.0-Optional", "CLOSED", "2026-12-08", "NOT_PLANNED")
        rows, baseline, bars, warnings = compute(OPTIONAL_WORKLOAD, status, date(2026, 12, 10))
        self.assertEqual((bars[-1]["added"], bars[-1]["burned"], warnings), (0, 0, []))

    def test_committed_optional_item_is_ordinary_added_scope(self):
        workload = {**OPTIONAL_WORKLOAD, "items": [{"title": "Planned", "days": 10},
                                                   {"ref": "nunit/console#40", "days": 3, "added": "2026-12-07"}]}
        status = status_for("nunit/console#40", "4.0-Optional")
        bars = compute(workload, status, date(2026, 12, 10))[2]
        self.assertEqual((bars[-1]["added"], bars[-1]["remaining"]), (3, 13))

    def test_optional_item_is_not_a_plan_warning(self):
        items = [{"ref": "nunit/console#1", "days": 4}, {"ref": "nunit/console#2", "days": 6},
                 {"ref": "nunit/console#40", "days": 3}]
        self.assertEqual(check_baseline(items, PLAN, set(), optional={"nunit/console#40"}), [])

    def test_open_optional_item_is_not_a_milestone_warning(self):
        items = [{"ref": "nunit/console#40", "days": 3}]
        self.assertEqual(check(items, status_for("nunit/console#40", "4.0-Optional")), [])

    def test_finished_optional_item_asks_to_move_it_to_the_release_milestone(self):
        items = [{"ref": "nunit/console#40", "days": 3, "project_url": ITEM}]
        status = status_for("nunit/console#40", "4.0-Optional", "CLOSED", "2026-12-08", "COMPLETED")
        data = milestones(open_titles={"nunit/console": ["4.0.0"], "nunit/loader": []})
        [w] = check_milestones(items, status, data, CONFIG, BASELINE, VIEW)
        self.assertIn("nunit/console#40", w)
        self.assertIn("move it to milestone 4.0.0 ", w)
        self.assertIn("set Added to 08 Dec", w)
        self.assertEqual(w.url, ITEM)


    def test_finished_before_the_beta_goes_to_the_beta_milestone(self):
        # The earliest open milestone in the repo's range: the work ships in the next release.
        items = [{"ref": "nunit/console#40", "days": 3}]
        status = status_for("nunit/console#40", "4.0-Optional", "CLOSED", "2026-12-08", "COMPLETED")
        data = milestones(open_titles={"nunit/console": ["4.0.0", "4.0.0-beta.6", "4.0-Optional"], "nunit/loader": []})
        [w] = check_milestones(items, status, data, CONFIG, BASELINE)
        self.assertIn("move it to milestone 4.0.0-beta.6 ", w)


def project_page(*nodes):
    return {"data": {"user": {"projectV2": {"items": {"nodes": list(nodes), "pageInfo": {"hasNextPage": False}}}}}}


def node(number, days=None):
    values = [{"field": {"name": "Days"}, "number": days}] if days is not None else []
    return {"isArchived": False, "databaseId": number,
            "content": {"__typename": "Issue", "repository": {"nameWithOwner": "nunit/console"}, "number": number},
            "fieldValues": {"nodes": values}}


class ItemsWithoutDays(unittest.TestCase):
    """Optional items may have no Days until someone starts them; everything else needs Days."""

    def fetch(self, *nodes):
        import update
        saved, update.gh_json = update.gh_json, lambda args: project_page(*nodes)
        try:
            warnings, undated = [], []
            items = fetch_items({"owner": "me", "number": 2}, warnings, set(), undated)
        finally:
            update.gh_json = saved
        return items, warnings, undated

    def test_issue_without_days_is_held_back_for_the_status_check(self):
        items, warnings, undated = self.fetch(node(1, 2), node(40))
        self.assertEqual([i["ref"] for i in items], ["nunit/console#1"])
        self.assertEqual(warnings, [])
        self.assertEqual([i["ref"] for i in undated], ["nunit/console#40"])

    def test_unstarted_optional_item_needs_no_days(self):
        self.assertEqual(check_undated([{"ref": "nunit/console#40"}], status_for("nunit/console#40", "4.0-Optional")), [])

    def test_started_optional_item_needs_days(self):
        status = status_for("nunit/console#40", "4.0-Optional")
        status["nunit/console#40"]["assignees"] = ["simoneb"]
        [w] = check_undated([{"ref": "nunit/console#40", "project_url": ITEM}], status)
        self.assertIn("nunit/console#40", w)
        self.assertIn("Days", w)
        self.assertEqual(w.url, ITEM)

    def test_finished_optional_item_needs_days(self):
        status = status_for("nunit/console#40", "4.0-Optional", "CLOSED", "2026-12-08", "COMPLETED")
        self.assertEqual(len(check_undated([{"ref": "nunit/console#40"}], status)), 1)

    def test_other_item_without_days_is_warned_about(self):
        [w] = check_undated([{"ref": "nunit/console#41"}], status_for("nunit/console#41", "4.0.0-beta.6"))
        self.assertIn("has no Days", w)

RELEASE_WORKLOAD = {"baseline_date": "2026-12-01", "work_start": "2026-12-02",
                    "items": [{"title": "Planned", "days": 14, "done": "2026-12-15"},
                              {"title": "Fix", "days": 14, "added": "2026-12-21"}]}


class Releases(unittest.TestCase):
    """Where the forecast puts beta.6 and 4.0, before and after beta.6 is released. x is in weeks on
    the chart's axis; week 1 starts Monday 30 Nov, so the end of a day d is at (d - 29 Nov).days / 7."""

    @staticmethod
    def x(d):
        return (d - date(2026, 11, 29)).days / 7

    def positions(self, today, released=None, workload=RELEASE_WORKLOAD):
        bars = compute(workload, {}, today)[2]
        proj = projection(bars, date(2026, 12, 2), today)
        return release_positions(bars, proj, date(2026, 12, 1), released and date.fromisoformat(released))

    def test_before_beta_the_releases_follow_work_complete(self):
        work = {**RELEASE_WORKLOAD, "items": [{"title": "Planned", "days": 14, "done": "2026-12-08"},
                                              {"title": "Left", "days": 7}]}
        pos = self.positions(date(2026, 12, 8), workload=work)
        # 14 days done in 7: 7 left take 3.5 days.
        self.assertAlmostEqual(pos["complete"], self.x(date(2026, 12, 8)) + 3.5 / 7)
        self.assertAlmostEqual(pos["beta"], pos["complete"] + 2 / 5)
        self.assertAlmostEqual(pos["final"], pos["beta"] + 2 + 2 / 5)
        self.assertFalse(pos["released"])

    def test_nothing_left_before_beta_still_forecasts_the_releases(self):
        pos = self.positions(date(2026, 12, 17), workload={**RELEASE_WORKLOAD, "items": RELEASE_WORKLOAD["items"][:1]})
        self.assertAlmostEqual(pos["complete"], self.x(date(2026, 12, 17)))
        self.assertAlmostEqual(pos["beta"], pos["complete"] + 2 / 5)

    def test_released_beta_stays_at_its_date(self):
        pos = self.positions(date(2026, 12, 22), released="2026-12-17")
        self.assertAlmostEqual(pos["beta"], self.x(date(2026, 12, 17)))
        self.assertTrue(pos["released"])

    def test_first_week_after_beta_uses_the_rate_before_it(self):
        # 14 days burned in the 16 days from 2 to 17 Dec; 14 left.
        pos = self.positions(date(2026, 12, 22), released="2026-12-17")
        self.assertAlmostEqual(pos["complete"], self.x(date(2026, 12, 22)) + 14 / (14 / 16) / 7)

    def test_final_waits_for_the_feedback_work(self):
        pos = self.positions(date(2026, 12, 22), released="2026-12-17")
        self.assertAlmostEqual(pos["final"], pos["complete"] + 2 / 5)

    def test_final_is_at_least_the_feedback_period_after_beta(self):
        work = {**RELEASE_WORKLOAD, "items": [{"title": "Planned", "days": 14, "done": "2026-12-15"},
                                              {"title": "Fix", "days": 1, "added": "2026-12-21"}]}
        pos = self.positions(date(2026, 12, 22), released="2026-12-17", workload=work)
        self.assertAlmostEqual(pos["final"], pos["beta"] + 2 + 2 / 5)

    def test_after_beta_the_rate_stays_the_one_before_it(self):
        # Feedback arrives slowly, so the burn after beta.6 measures demand, not speed: the forecast keeps
        # the rate from before beta.6 (14 days in the 16 days from 2 to 17 Dec).
        work = {**RELEASE_WORKLOAD, "items": [{"title": "Planned", "days": 14, "done": "2026-12-15"},
                                              {"title": "Fix done", "days": 4, "added": "2026-12-18", "done": "2026-12-22"},
                                              {"title": "Fix", "days": 6, "added": "2026-12-21"}]}
        pos = self.positions(date(2026, 12, 25), released="2026-12-17", workload=work)
        self.assertAlmostEqual(pos["complete"], self.x(date(2026, 12, 25)) + 6 / (14 / 16) / 7)

    def test_chart_has_a_point_at_the_beta(self):
        # Without it, the line from the last week's end would start rising before the beta.
        work = {**RELEASE_WORKLOAD, "beta": {"name": "beta.6", "released": "2026-12-17"}}
        bars = compute(work, {}, date(2026, 12, 25))[2]
        [point] = [b for b in bars if b["label"] == "beta.6"]
        self.assertAlmostEqual(point["x"], self.x(date(2026, 12, 17)))
        self.assertEqual(point["remaining"], 0)
        self.assertEqual([b["x"] for b in bars], sorted(b["x"] for b in bars))

    def test_no_beta_point_before_it_is_released(self):
        work = {**RELEASE_WORKLOAD, "beta": {"name": "beta.6", "released": None}}
        bars = compute(work, {}, date(2026, 12, 25))[2]
        self.assertFalse([b for b in bars if b["label"] == "beta.6"])


class ReleaseLabels(unittest.TestCase):
    def test_do_not_cover_the_figure_beside_the_last_point(self):
        bar = lambda x, left: {"x": x, "orig_left": 0 if x > 1 else 100, "added_left": left, "removed": 0}
        for narrow in (False, True):
            for left in (0, 3, 6, 12, 20):
                with self.subTest(narrow=narrow, left=left):
                    proj = {"x": 4.14, "complete": 4.3, "beta": 3.57, "final": 5.97, "released": True, "elapsed": 27}
                    svg = area_svg([bar(0.3, 0), bar(3.57, 0), bar(4.14, left)], 100, narrow, proj)
                    tx, ty = map(float, re.search(r'<text x="([\d.]+)" y="([\d.]+)" class="value"', svg).groups())
                    for m in re.findall(r'<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)" rx="4"', svg):
                        x, y, w, h = map(float, m)
                        self.assertFalse(x < tx + 14 and tx < x + w and y < ty and ty - 9 < y + h, m)


class AssumptionsBox(unittest.TestCase):
    """The box in the chart's upper right mustn't cover the label that marks removed work."""

    def boxes(self, narrow, x):
        bar = lambda x, left, removed: {"x": x, "orig_left": left, "added_left": 0, "removed": removed}
        bars = [bar(0.3, 100, 0), bar(x, 0, 4)]
        proj = {"x": x, "complete": x, "beta": x, "final": x + 2.4, "released": True, "elapsed": 23}
        svg = area_svg(bars, 100, narrow, proj)
        label_x, label_y = map(float, re.search(r'<text x="([\d.]+)" y="([\d.]+)" class="marker-label"', svg).groups())
        rects = [tuple(map(float, m)) for m in re.findall(
            r'<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)" rx="4" class="callout-box"', svg)]
        return label_x, label_y, max(rects, key=lambda r: r[2])

    def test_goes_below_the_label_when_they_would_overlap(self):
        for narrow in (False, True):
            with self.subTest(narrow=narrow):
                _, label_y, (_, box_y, _, _) = self.boxes(narrow, 3.57)
                self.assertGreater(box_y, label_y + 3)

    def test_stays_at_the_top_when_the_label_ends_before_it(self):
        _, label_y, (_, box_y, _, _) = self.boxes(False, 1)
        self.assertLess(box_y, label_y)


if __name__ == "__main__":
    unittest.main()


PLAN = {"days": 10, "items": {"nunit/console#1": 4, "nunit/console#2": 6}}


class OriginalPlan(unittest.TestCase):
    def check(self, items, no_days=()):
        return check_baseline(items, PLAN, set(no_days))

    def test_project_agreeing_with_the_plan_gives_no_warning(self):
        items = [{"ref": "nunit/console#1", "days": 4}, {"ref": "nunit/console#2", "days": 6},
                 {"ref": "nunit/console#3", "days": 2, "added": "2026-12-05"}]
        self.assertEqual(self.check(items), [])

    def test_new_item_without_added_date(self):
        items = [{"ref": "nunit/console#1", "days": 4}, {"ref": "nunit/console#2", "days": 6},
                 {"ref": "nunit/agent#25", "days": 4}]
        [w] = self.check(items)
        self.assertIn("nunit/agent#25", w)
        self.assertIn("Added date", w)

    def test_changed_days(self):
        items = [{"ref": "nunit/console#1", "days": 5}, {"ref": "nunit/console#2", "days": 6}]
        [w] = self.check(items)
        self.assertIn("nunit/console#1", w)
        self.assertIn("5", w)
        self.assertIn("4", w)

    def test_item_gone_from_the_project(self):
        [w] = self.check([{"ref": "nunit/console#1", "days": 4}])
        self.assertIn("nunit/console#2", w)
        self.assertIn("not in the project", w)

    def test_item_without_days_is_left_to_its_own_warning(self):
        self.assertEqual(self.check([{"ref": "nunit/console#1", "days": 4}], no_days=["nunit/console#2"]), [])

    def test_planned_item_with_an_added_date(self):
        items = [{"ref": "nunit/console#1", "days": 4}, {"ref": "nunit/console#2", "days": 6, "added": "2026-12-05"}]
        [w] = self.check(items)
        self.assertIn("nunit/console#2", w)
        self.assertIn("Added date", w)

    def test_removed_item_still_belongs_to_the_plan(self):
        items = [{"ref": "nunit/console#1", "days": 4},
                 {"ref": "nunit/console#2", "days": 6, "removed": {"date": "2026-12-05", "reason": "x"}}]
        self.assertEqual(self.check(items), [])

    def test_item_without_an_issue_is_matched_by_title(self):
        plan = {"days": 2, "items": {"Release housekeeping": 2}}
        self.assertEqual(check_baseline([{"title": "Release housekeeping", "days": 2}], plan, set()), [])


VIEW = "https://github.com/users/me/projects/2/views/2"
ITEM = VIEW + "?pane=issue&itemId=77"


class ProjectLinks(unittest.TestCase):
    """Warnings fixed in the project link to the item there, or to the project when there's no item."""

    def test_project_url(self):
        project = {"owner": "me", "number": 2, "view": 2}
        self.assertEqual(project_url(project), VIEW)
        self.assertEqual(project_url(project, 77), ITEM)

    def test_project_fix_is_shown_with_a_link_to_the_project(self):
        html = warning_html(ProjectFix("nunit/a#1 has no Days.", ITEM))
        self.assertIn(f'<a href="{ITEM.replace("&", "&amp;")}">Open in the project</a>', html)

    def test_other_warnings_have_no_project_link(self):
        self.assertNotIn("Open in the project", warning_html("nunit/a#1 is new."))

    def test_baseline_warning_links_to_the_item(self):
        items = [{"ref": "nunit/console#1", "days": 4}, {"ref": "nunit/console#2", "days": 6},
                 {"ref": "nunit/agent#25", "days": 4, "project_url": ITEM}]
        [w] = check_baseline(items, PLAN, set(), VIEW)
        self.assertEqual(w.url, ITEM)

    def test_baseline_item_gone_from_the_project_links_to_the_project(self):
        [w] = check_baseline([{"ref": "nunit/console#1", "days": 4}], PLAN, set(), VIEW)
        self.assertEqual(w.url, VIEW)

    def test_closed_as_not_planned_links_to_the_item(self):
        workload = {"baseline_date": "2026-12-01", "items": [{"ref": "nunit/console#1", "days": 4, "project_url": ITEM}]}
        status = {"nunit/console#1": {"state": "CLOSED", "reason": "NOT_PLANNED", "closed": "2026-12-03",
                                      "open_prs": [], "assignees": []}}
        [w] = compute(workload, status, date(2026, 12, 7))[3]
        self.assertEqual(w.url, ITEM)

    def test_item_without_milestone_links_to_the_item(self):
        [w] = check_milestones([{"ref": "nunit/console#3", "days": 2, "project_url": ITEM}],
                               {"nunit/console#3": {"milestone": None}}, milestones(), CONFIG, BASELINE, VIEW)
        self.assertEqual(w.url, ITEM)

    def test_issue_missing_from_the_project_links_to_the_project(self):
        [w] = check_milestones([], {}, milestones(console_beta=[issue(5)]), CONFIG, BASELINE, VIEW)
        self.assertEqual(w.url, VIEW)


class ProjectChanges(unittest.TestCase):
    """Notes on changes since the last update: in plain words, with a hint and a link to check them."""

    def test_changed_days(self):
        [w] = estimate_changes({"nunit/console#10": {"days": 3}},
                               [{"ref": "nunit/console#10", "days": 4, "project_url": ITEM}], VIEW)
        self.assertEqual(w, "nunit/console#10: Days changed from 3 to 4 since the last update. "
                            "If that wasn't intended, change it back.")
        self.assertEqual(w.url, ITEM)

    def test_several_changes_are_listed_together(self):
        [w] = estimate_changes({"nunit/console#10": {"days": 2, "provisional": True}},
                               [{"ref": "nunit/console#10", "days": 3, "added": "2026-12-11"}], VIEW)
        self.assertEqual(w, "nunit/console#10: Days changed from 2 to 3, the estimate is no longer provisional, "
                            "and Added was set to 11 Dec since the last update. "
                            "If that wasn't intended, change it back.")

    def test_new_item(self):
        [w] = estimate_changes({}, [{"ref": "nunit/agent#25", "days": 4, "provisional": True, "project_url": ITEM}], VIEW)
        self.assertEqual(w, "nunit/agent#25 was added to the project with 4 Days, provisional. "
                            "If that wasn't intended, remove it.")
        self.assertEqual(w.url, ITEM)

    def test_deleted_item(self):
        [w] = estimate_changes({"nunit/console#20": {"days": 1}}, [], VIEW)
        self.assertEqual(w, "nunit/console#20 (1 day) was deleted from the project. If that wasn't intended, "
                            "put it back. To drop planned work, give it a Removed date instead of deleting it.")
        self.assertEqual(w.url, VIEW)

    def test_removed_date_set(self):
        [w] = estimate_changes({"nunit/console#10": {"days": 3}},
                               [{"ref": "nunit/console#10", "days": 3,
                                 "removed": {"date": "2026-12-09", "reason": "Moved"}}], VIEW)
        self.assertIn("Removed was set to 09 Dec", w)

    def test_no_change_no_note(self):
        self.assertEqual(estimate_changes({"nunit/console#10": {"days": 3}},
                                          [{"ref": "nunit/console#10", "days": 3}], VIEW), [])
