# Retrieve and validate a pair of monthly Slurm accounting exports.

from __future__ import annotations

import argparse
import fcntl
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import date
from itertools import chain
from pathlib import Path
from typing import Iterator

from .sacct import REPORT_COLUMNS, SacctFormatError, read_sacct

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
BILLING_COLUMNS = ("Cluster", "Accounts", "Login", "TresName", "Used")


class RetrievalError(RuntimeError):
    pass


def month_bounds(month: str) -> tuple[date, date]:
    # Use the first day of the following month as the end boundary.
    if not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", month):
        raise ValueError("month must use YYYY-MM")
    try:
        start = date.fromisoformat(f"{month}-01")
        if start.month == 12:
            end = date(start.year + 1, 1, 1)
        else:
            end = start.replace(month=start.month + 1)
    except ValueError:
        raise ValueError("month must have a valid start and a representable next month") from None
    return start, end


@dataclass(frozen=True)
class AccountingRequest:
    cluster: str
    account: str
    month: str

    def __post_init__(self) -> None:
        for label, value in (("cluster", self.cluster), ("account", self.account)):
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", value):
                raise ValueError(f"{label} must be a single Slurm name")
        if self.cluster.casefold() == "all":
            raise ValueError("cluster must identify one cluster")
        month_bounds(self.month)

    def commands(self) -> tuple[list[str], list[str]]:
        start, end = month_bounds(self.month)
        jobs = [
            "sacct", "--allusers", "--allocations",
            f"--accounts={self.account}", f"--clusters={self.cluster}",
            f"--starttime={start}", f"--endtime={end}",
            "--duplicates", "--array", "--parsable2", "--noheader",
            f"--format={','.join(REPORT_COLUMNS)}",
        ]
        billing = [
            "sreport", "--noheader", "--parsable2", "-t", "Seconds", "-T", "billing",
            "cluster", "AccountUtilizationByUser", f"Clusters={self.cluster}",
            f"Accounts={self.account}", f"Start={start}T00:00:00",
            f"End={end}T00:00:00", f"Format={','.join(BILLING_COLUMNS)}",
        ]
        return jobs, billing


@dataclass(frozen=True)
class Exports:
    jobs: Path
    billing: Path

    @classmethod
    def in_directory(cls, directory: Path) -> Exports:
        return cls(directory / "sacct.txt", directory / "sreport.txt")


@dataclass(frozen=True)
class ValidatedExports:
    files: Exports
    job_rows: int
    billing_rows: int
    billing_format: str
    source: str


def _run_to_file(command: list[str], destination: Path) -> None:
    name = command[0]
    env = os.environ.copy()
    env["SLURM_TIME_FORMAT"] = "standard"
    env["SLURM_BITSTR_LEN"] = "0"
    with destination.open("wb") as output:
        try:
            result = subprocess.run(
                command, stdout=output, stderr=subprocess.PIPE, env=env,
                stdin=subprocess.DEVNULL, check=False,
            )
        except FileNotFoundError:
            raise RetrievalError(f"{name} was not found. Load the Slurm environment on Alpine.") from None
        except PermissionError:
            raise RetrievalError(f"permission denied while starting {name}") from None
        diagnostic = result.stderr.lower()
        denied = any(hint in diagnostic for hint in (
            b"permission denied", b"access denied", b"not authorized", b"unauthorized",
            b"authentication failure", b"insufficient privilege",
        ))
        if denied:
            raise RetrievalError(f"{name} reported an accounting permission error (exit {result.returncode})")
        if result.returncode != 0:
            raise RetrievalError(
                f"{name} exited with status {result.returncode}. Check the Slurm environment and accounting access."
            )
        if re.search(rb"(?m)^(?:[^:\n]+: )?(?:error|fatal):", diagnostic):
            raise RetrievalError(f"{name} reported an accounting error. Check the Slurm command diagnostics.")
        if output.tell() == 0:
            raise RetrievalError(f"{name} returned empty output. Check the report window and accounting access.")


def _validate_billing(path: Path, request: AccountingRequest, *, allow_legacy: bool) -> tuple[int, str]:
    # New exports carry billing seconds. Legacy display files retain their original units.
    with path.open(encoding="utf-8") as source:
        lines = ((number, line.strip()) for number, line in enumerate(source, 1) if line.strip())
        first = next(lines, None)
        if first is None:
            raise RetrievalError("sreport returned empty output")
        if allow_legacy and re.fullmatch(r"-+", first[1]):
            if next(lines, (0, ""))[1].startswith("Cluster/Account/User Utilization "):
                usage = next(lines, (0, ""))[1]
                if usage == "Usage reported in TRES Hours":
                    return _validate_legacy_billing(lines, request)
            raise RetrievalError("unrecognized legacy sreport header")

        count = 0
        matching_account = False
        for number, line in chain((first,), lines):
            fields = [value.strip() for value in line.split("|")]
            if len(fields) != len(BILLING_COLUMNS):
                raise RetrievalError(f"sreport line {number}: expected five pipe-delimited fields")
            cluster, account, _, tres, used = fields
            if (cluster != request.cluster or not account or tres.casefold() != "billing"
                    or not re.fullmatch(r"[0-9]+", used)):
                raise RetrievalError(f"sreport line {number}: invalid cluster, account, resource, or usage")
            count += 1
            matching_account |= account == request.account
        if not matching_account:
            raise RetrievalError("sreport has no billing rows for the requested account")
        return count, "billing seconds"


def _validate_legacy_billing(
    lines: Iterator[tuple[int, str]], request: AccountingRequest,
) -> tuple[int, str]:
    # The legacy report may truncate logins. Check the export without using it for rankings.
    divider = next(lines, (0, ""))[1]
    header = next(lines, (0, ""))[1]
    rule = next(lines, (0, ""))[1]
    if (not re.fullmatch(r"-+", divider) or not re.fullmatch(r"[- ]+", rule)
            or header.split() != ["Cluster", "Account", "Login", "Proper", "Name", "TRES", "Name", "Used"]):
        raise RetrievalError("unrecognized legacy sreport columns")
    count = 0
    matching_account = False
    for number, line in lines:
        fields = line.split()
        if (len(fields) < 4 or fields[0] != request.cluster
                or fields[-2].casefold() != "billing" or not re.fullmatch(r"[0-9]+", fields[-1])):
            raise RetrievalError(f"sreport line {number}: invalid legacy billing row")
        count += 1
        matching_account |= fields[1] == request.account
    if not matching_account:
        raise RetrievalError("sreport has no billing rows for the requested account")
    return count, "legacy billing hours"


def _validate_jobs(path: Path, request: AccountingRequest) -> int:
    count = 0
    try:
        for job in read_sacct(path):
            if job.cluster != request.cluster or job.account != request.account:
                raise RetrievalError(f"sacct line {job.line_number}: unexpected account or cluster")
            count += 1
    except SacctFormatError as exc:
        raise RetrievalError(f"sacct: {exc}") from None
    return count


def _snapshot_directory(request: AccountingRequest, data_dir: Path) -> Path:
    return data_dir.resolve() / request.cluster / request.account / request.month


def load_saved(
    request: AccountingRequest, *, data_dir: Path = DATA_DIR, files: Exports | None = None,
) -> ValidatedExports:
    # Resolve the saved pair once so a concurrent refresh cannot mix versions.
    if files is None:
        directory = _snapshot_directory(request, data_dir)
        files = Exports.in_directory((directory / "current").resolve(strict=True))
    job_rows = _validate_jobs(files.jobs, request)
    billing_rows, billing_format = _validate_billing(files.billing, request, allow_legacy=True)
    return ValidatedExports(files, job_rows, billing_rows, billing_format, "saved files")


def retrieve_alpine(
    request: AccountingRequest, *, data_dir: Path = DATA_DIR, refresh: bool = False,
) -> ValidatedExports:
    directory = _snapshot_directory(request, data_dir)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    current = directory / "current"
    # Serialize live runs for the same request so simultaneous cache misses query once.
    with (directory / ".retrieve.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if current.is_symlink() and not refresh:
            return load_saved(request, data_dir=data_dir)

        generation = Path(tempfile.mkdtemp(prefix="export-", dir=directory))
        files = Exports.in_directory(generation)
        try:
            jobs, billing = request.commands()
            _run_to_file(jobs, files.jobs)
            job_rows = _validate_jobs(files.jobs, request)
            _run_to_file(billing, files.billing)
            billing_rows, billing_format = _validate_billing(files.billing, request, allow_legacy=False)
            # Publish both files together. A refresh keeps the prior pair available.
            pointer = generation / ".current"
            pointer.symlink_to(generation.name, target_is_directory=True)
            pointer.replace(current)
        except Exception:
            shutil.rmtree(generation)
            raise
        return ValidatedExports(files, job_rows, billing_rows, billing_format, "Alpine")


def main() -> None:
    parser = argparse.ArgumentParser(description="Retrieve or validate monthly Slurm accounting exports.")
    parser.add_argument("mode", choices=("alpine", "local"))
    parser.add_argument("--month", required=True, help="Report month in YYYY-MM form")
    parser.add_argument("--account", default="csu-general")
    parser.add_argument("--cluster", default="alpine")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--refresh", action="store_true", help="Fetch a fresh pair in Alpine mode")
    parser.add_argument("--sacct-file", type=Path, help="Existing job export for local mode")
    parser.add_argument("--sreport-file", type=Path, help="Existing billing export for local mode")
    args = parser.parse_args()
    try:
        request = AccountingRequest(args.cluster, args.account, args.month)
    except ValueError as exc:
        parser.error(str(exc))
    if args.mode == "alpine" and (args.sacct_file is not None or args.sreport_file is not None):
        parser.error("file overrides are for local mode")
    if args.mode == "local" and args.refresh:
        parser.error("--refresh is for Alpine mode")
    if (args.sacct_file is None) != (args.sreport_file is None):
        parser.error("provide both --sacct-file and --sreport-file")
    try:
        if args.mode == "alpine":
            result = retrieve_alpine(request, data_dir=args.data_dir, refresh=args.refresh)
        else:
            files = Exports(args.sacct_file, args.sreport_file) if args.sacct_file is not None else None
            result = load_saved(request, data_dir=args.data_dir, files=files)
    except (OSError, RetrievalError) as exc:
        parser.exit(1, f"Slurm accounting export failed: {exc}\n")
    except UnicodeError:
        parser.exit(1, "Slurm accounting export failed: expected UTF-8 files\n")

    print(f"Validated {result.job_rows:,} sacct rows and {result.billing_rows:,} sreport rows "
          f"({result.billing_format}) from {result.source}.")
    print(f"sacct: {result.files.jobs}")
    print(f"sreport: {result.files.billing}")


if __name__ == "__main__":
    main()
