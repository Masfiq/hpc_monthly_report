from datetime import date
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from hpc_report.sources import AccountingRequest, Exports, RetrievalError, load_saved, month_bounds, retrieve_alpine

JOBS = (
    b"123|test_user|test-account|PENDING|2026-12-02T12:00:00|Unknown|Unknown|0|0|test-cluster\n"
)
BILLING = b"test-cluster|test-account||billing|7200\ntest-cluster|test-account|test_user|billing|7200\n"
LEGACY_BILLING = (
    b"----------------------------------------\n"
    b"Cluster/Account/User Utilization 2026-12-01T00:00:00 - 2026-12-31T23:59:59 (2678400 secs)\n"
    b"Usage reported in TRES Hours\n"
    b"----------------------------------------\n"
    b"Cluster Account Login Proper Name TRES Name Used\n"
    b"------- ------- ----- ----------- --------- ----\n"
    b"test-cluster test-account test_user billing 2\n"
)


def command_result(payload, *, code=0, stderr=b""):
    def run(command, *, stdout, **kwargs):
        stdout.write(payload)
        return CompletedProcess(command, code, stderr=stderr)

    return run


class AccountingSourceTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data_dir = Path(temp.name)
        self.request = AccountingRequest("test-cluster", "test-account", "2026-12")

    def test_calendar_bounds(self):
        self.assertEqual(month_bounds("2026-12"), (date(2026, 12, 1), date(2027, 1, 1)))
        self.assertEqual(month_bounds("2028-02"), (date(2028, 2, 1), date(2028, 3, 1)))
        for month in ("2026-2", "2026-13", "0000-01"):
            with self.subTest(month=month), self.assertRaises(ValueError):
                month_bounds(month)

    def test_retrieves_once_then_reuses_the_validated_pair(self):
        jobs = command_result(JOBS)
        billing = command_result(BILLING)
        with patch("hpc_report.sources.subprocess.run",
                   side_effect=lambda command, **kwargs: {"sacct": jobs, "sreport": billing}[command[0]](
                       command, **kwargs
                   )) as run:
            result = retrieve_alpine(self.request, data_dir=self.data_dir)
            reused = retrieve_alpine(self.request, data_dir=self.data_dir)
            local = load_saved(self.request, data_dir=self.data_dir)

        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0], [
            "sacct", "--allusers", "--allocations", "--accounts=test-account", "--clusters=test-cluster",
            "--starttime=2026-12-01", "--endtime=2027-01-01", "--duplicates", "--array", "--parsable2", "--noheader",
            "--format=JobIDRaw,User,Account,State,Submit,Start,End,AllocCPUS,ElapsedRaw,Cluster,JobID",
        ])
        self.assertEqual(run.call_args_list[1].args[0], [
            "sreport", "--noheader", "--parsable2", "-t", "Seconds", "-T", "billing", "cluster",
            "AccountUtilizationByUser", "Clusters=test-cluster", "Accounts=test-account",
            "Start=2026-12-01T00:00:00", "End=2027-01-01T00:00:00",
            "Format=Cluster,Accounts,Login,TresName,Used",
        ])
        self.assertEqual((result.job_rows, result.billing_rows), (1, 2))
        self.assertEqual(result.files.jobs.read_bytes(), JOBS)
        self.assertEqual(result.files.billing.read_bytes(), BILLING)
        self.assertEqual(result.files, reused.files)
        self.assertEqual(reused, local)

    def test_local_reads_legacy_files_without_slurm(self):
        files = Exports(self.data_dir / "october_jobs.txt", self.data_dir / "october_su.txt")
        files.jobs.write_bytes(JOBS)
        files.billing.write_bytes(LEGACY_BILLING)
        with patch("hpc_report.sources.subprocess.run") as run:
            result = load_saved(self.request, files=files)
        run.assert_not_called()
        self.assertEqual(result.billing_format, "legacy billing hours")
        self.assertEqual(result.billing_rows, 1)

    def test_command_failure_leaves_previous_pair_available(self):
        jobs = command_result(JOBS)
        billing = command_result(BILLING)

        def run_pair(command, **kwargs):
            return (jobs if command[0] == "sacct" else billing)(command, **kwargs)

        with patch("hpc_report.sources.subprocess.run", side_effect=run_pair):
            previous = retrieve_alpine(self.request, data_dir=self.data_dir)

        jobs = command_result(JOBS.replace(b"123", b"456"))
        billing = command_result(b"partial output", code=1, stderr=b"Access denied")
        with patch("hpc_report.sources.subprocess.run", side_effect=run_pair):
            with self.assertRaisesRegex(RetrievalError, "sreport.*permission"):
                retrieve_alpine(self.request, data_dir=self.data_dir, refresh=True)
        saved = load_saved(self.request, data_dir=self.data_dir)
        self.assertEqual(saved.files, previous.files)
        self.assertEqual(saved.files.jobs.read_bytes(), JOBS)
        self.assertEqual(saved.files.billing.read_bytes(), BILLING)

        billing = command_result(BILLING)
        with patch("hpc_report.sources.subprocess.run", side_effect=run_pair):
            refreshed = retrieve_alpine(self.request, data_dir=self.data_dir, refresh=True)
        self.assertNotEqual(refreshed.files, previous.files)
        self.assertEqual(refreshed.files.jobs.read_bytes(), JOBS.replace(b"123", b"456"))
        self.assertEqual(load_saved(self.request, data_dir=self.data_dir).files, refreshed.files)

    def test_missing_and_unexecutable_commands(self):
        for error, message in [(FileNotFoundError(), "not found"), (PermissionError(), "permission denied")]:
            with self.subTest(message=message), patch("hpc_report.sources.subprocess.run", side_effect=error):
                with self.assertRaisesRegex(RetrievalError, message):
                    retrieve_alpine(self.request, data_dir=self.data_dir)

    def test_failed_jobs_do_not_trigger_billing_or_publish_a_pair(self):
        for payload, code, message in [
            (b"partial", 2, "status 2"),
            (b"", 0, "empty output"),
            (b"malformed", 0, "expected 10"),
        ]:
            with self.subTest(message=message), patch(
                "hpc_report.sources.subprocess.run", side_effect=command_result(payload, code=code)
            ) as run:
                with self.assertRaisesRegex(RetrievalError, message):
                    retrieve_alpine(self.request, data_dir=self.data_dir)
                self.assertEqual(run.call_count, 1)
        with self.assertRaises(FileNotFoundError):
            load_saved(self.request, data_dir=self.data_dir)

    def test_invalid_billing_does_not_publish_a_pair(self):
        for payload, message in [(b" \n", "empty output"), (b"malformed\n", "five pipe-delimited fields")]:
            with self.subTest(message=message), patch(
                "hpc_report.sources.subprocess.run", side_effect=lambda command, **kwargs: command_result(
                    JOBS if command[0] == "sacct" else payload
                )(command, **kwargs)
            ):
                with self.assertRaisesRegex(RetrievalError, message):
                    retrieve_alpine(self.request, data_dir=self.data_dir)
        with self.assertRaises(FileNotFoundError):
            load_saved(self.request, data_dir=self.data_dir)
