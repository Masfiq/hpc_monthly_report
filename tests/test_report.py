from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from hpc_report.analysis import analyze, summarize_jobs
from hpc_report.report import render_reports, saved_history, write_reports
from hpc_report.sacct import parse_sacct
from hpc_report.sources import AccountingRequest, Exports, load_saved


def job(raw, display, state, submit, user="tester"):
    return (
        f"{raw}|{user}|csu-general|{state}|{submit}|Unknown|Unknown|0|0|alpine"
        + (f"|{display}" if display else "")
    )


class MonthlyReportTests(TestCase):
    def setUp(self):
        self.request = AccountingRequest("alpine", "csu-general", "2026-10")

    def test_job_scope_boundaries_requeues_and_array_members(self):
        october = "2026-10-01T00:00:00"
        september = "2026-09-30T23:59:59"
        november = "2026-11-01T00:00:00"
        rows = [
            job("11", "10_1", "FAILED", october),
            job("12", "10_2", "PENDING", october),
            job("11", "10_1", "COMPLETED", "2026-10-02T00:00:00"),
            job("12", "10_2", "PENDING", october),
            job("11.batch", "10_1.batch", "FAILED", october),
            job("21", "20+0", "CANCELLED by 123", october, "second-user"),
            job("22", "20+1", "CANCELLED by 123", october, "second-user"),
            job("30", "30", "FAILED", september),
            job("30", "30", "COMPLETED", october),
            job("40", "40", "COMPLETED", november),
            job("50", "50", "PENDING", october, ""),
            job("60", "60", "PENDING", "Unknown"),
        ]
        result = summarize_jobs(parse_sacct(reversed(rows)), self.request)
        self.assertEqual((result.count, result.active_users), (3, 2))
        self.assertEqual(dict(result.states), {"MIXED": 1, "CANCELLED": 1, "PENDING": 1})
        self.assertTrue(any("missing submit" in note for note in result.notes))
        self.assertTrue(any("user identities" in note for note in result.notes))

    def test_precise_billing_threshold_html_escaping_and_history(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            files = Exports(root / "jobs", root / "billing")
            files.jobs.write_text(job("10", "", "COMPLETED", "2026-10-01T00:00:00") + "\n")
            files.billing.write_text(
                "alpine|csu-general||billing|300000000\n"
                "alpine|csu-general|<script>private</script>|billing|144000001\n"
                "alpine|csu-general|at-limit|billing|144000000\n"
                "alpine|csu-general-child|excluded|billing|999999999\n"
            )
            exports = load_saved(self.request, files=files)
            jobs, billing = analyze(exports, self.request, Fraction(40000))
            self.assertEqual(billing.total, Fraction(300000000, 3600))
            self.assertEqual(len(billing.rankings), 2)
            self.assertEqual(len(billing.above), 1)
            self.assertIn("Provisional", " ".join(jobs.notes))

            history = (("2026-09", Fraction(1)), ("2026-10", billing.total))
            compact, detailed = render_reports(
                self.request, jobs, billing, Fraction(40000), history, generated="2026-12-03"
            )
            for document in (compact, detailed):
                self.assertIn("User 01", document)
                self.assertIn("40,000.0003", document)
                self.assertNotIn("private</script>", document)
                self.assertNotIn("<script", document)
            self.assertIn("2026-09", detailed)
            self.assertNotIn("2026-09", compact)

            public, _ = render_reports(
                self.request, jobs, billing, Fraction(40000), (), generated="2026-12-03",
                anonymize=False,
            )
            self.assertIn("&lt;script&gt;private&lt;/script&gt;", public)
            self.assertNotIn("<script", public)

            paths = write_reports(root / "reports", self.request.month, (compact, detailed))
            self.assertEqual([path.name for path in paths],
                             ["summary_2026-10.html", "monthly_report_2026-10.html"])
            self.assertEqual(paths[1].read_text(), detailed)

    def test_legacy_total_is_available_at_whole_hour_precision(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            files = Exports(root / "jobs", root / "billing")
            files.jobs.write_text(job("10", "", "COMPLETED", "2026-10-01T00:00:00") + "\n")
            files.billing.write_text(
                "---\nCluster/Account/User Utilization 2026-10-01T00:00:00 - 2026-10-31T23:59:59 (2678400 secs)\n"
                "Usage reported in TRES Hours\n---\nCluster Account Login Proper Name TRES Name Used\n"
                "--- --- --- --- --- ---\nalpine csu-general billing 123\n"
                "alpine csu-general account+ Person Name billing 123\n"
            )
            exports = load_saved(self.request, files=files)
            _, billing = analyze(exports, self.request, Fraction(40000))
            self.assertEqual(billing.total, 123)
            self.assertIsNone(billing.rankings)
            self.assertIsNone(billing.above)
            self.assertEqual(saved_history(self.request, root, Fraction(40000), billing.total),
                             (("2026-10", Fraction(123)),))
