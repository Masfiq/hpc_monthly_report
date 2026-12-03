from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from hpc_report.sacct import SacctFormatError, parse_sacct, read_sacct

ROW = (
    "123|test_user|test-account|COMPLETED|2026-09-30T23:58:00|"
    "2026-09-30T23:59:00|2026-10-01T00:03:00|4|240|test-cluster"
)


class SacctTests(TestCase):
        #     It checks whether can read a saved Slurm file and correctly interpret a job that crosses a month boundary.

        # For example, a job might be submitted on September 30 but finish on October 1.

        # This matters because the program should distinguish the submission month from the execution month.
    def test_reads_saved_row_with_month_boundary(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.txt"
            path.write_text(ROW + "\n", encoding="utf-8")
            record, = read_sacct(path)
        self.assertEqual(record.job_id_raw, "123")
        self.assertEqual(record.user, "test_user")
        self.assertEqual(record.submit, datetime(2026, 9, 30, 23, 58))
        self.assertEqual(record.end, datetime(2026, 10, 1, 0, 3))
        self.assertEqual(record.alloc_cpus, 4)
        self.assertEqual(record.elapsed_seconds, 240)

    # checks whether the parser correctly distinguishes missing values from the actual number zero.

    def test_pending_and_missing_values_preserve_reported_zero(self):
        row = "124|test_user|test-account|PENDING|2026-10-02T11:05:00|None|Unknown||0|test-cluster"
        record, = parse_sacct([row])
        self.assertEqual(record.state, "PENDING")
        self.assertIsNone(record.start)
        self.assertIsNone(record.end)
        self.assertIsNone(record.alloc_cpus)
        self.assertEqual(record.elapsed_seconds, 0)

    # checks whether parser preserves Slurm job IDs, including array jobs, job steps, and duplicate records.

    def test_preserves_step_and_array_rows(self):
        ids = ["123_4", "123_[5-8%2]", "123_4.batch", "123_4"]
        records = list(parse_sacct(ROW.replace("123|", f"{job_id}|", 1) for job_id in ids))
        self.assertEqual([record.job_id_raw for record in records], ids)
        self.assertEqual([record.is_step for record in records], [False, False, True, False])


    # Invalid records raise useful errors identifying the line and field, without exposing the sample username in the error text.

    def test_validation_errors_identify_line_and_field_without_row_content(self):
        invalid = [
            (ROW.replace("|240|", "|-1|"), "ElapsedRaw"),
            (ROW.replace("2026-09-30T23:58:00", "2026-09-31T23:58:00"), "Submit"),
            (ROW.replace("|test-account|", "||"), "Account"),
            (ROW + "||", "expected 10"),
            (ROW.replace("123|", "job|", 1), "JobIDRaw"),
        ]
        for row, message in invalid:
            with self.subTest(message=message):
                with self.assertRaisesRegex(SacctFormatError, f"line 3: .*{message}") as error:
                    list(parse_sacct([ROW, "\n", row]))
                self.assertNotIn("test_user", str(error.exception))


    # It verifies that your parser rejects a file containing no actual accounting records.

    def test_rejects_empty_export(self):
        with self.assertRaisesRegex(SacctFormatError, "no accounting records"):
            list(parse_sacct(["\n"]))
