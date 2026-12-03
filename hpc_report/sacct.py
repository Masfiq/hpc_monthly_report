#The program reads data from an existing file, such as october_jobs.txt, instead of running the sacct command again.
# headerless: The file does not contain column names in its first row. This is because I used --noheader in my Slurm command.
# sacct -  Slurm's accounting command, which retrieves information about jobs.

# --parsable2 -  An option that produces output with fields separated by | (pipe characters), making the data easier to process in Python.



from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator

COLUMNS = (
    "JobIDRaw", "User", "Account", "State", "Submit", "Start", "End",
    "AllocCPUS", "ElapsedRaw", "Cluster",
)

# This is a set of text values that Slurm may use when a field has no value. The parser strips surrounding whitespace and compares the text case insensitively. For example, a pending job with Start=Unknown gets a Python value of None. A reported ElapsedRaw of 0 stays the integer 0
REPORT_COLUMNS = (*COLUMNS, "JobID")
MISSING = {"", "unknown", "none", "n/a", "(null)"}

# 
# 
# 2026-09-30T07:37:22
# year month day hour minute second

TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}")


INTEGER = re.compile(r"[0-9]+")

# JOB_ID - Validate Slurm job identifiers
#Slurm has several types of job identifiers, not just a simple number.

# 
# Slurm Job ID	Meaning
# 11734711	Normal job
# 11734711_3	Job array task 3
# 11734711_[1-10]	Grouped array-task representation
# 11734711.batch	Batch job step
# 11734711.extern	External job step
# 11734711.0	Numbered job step
# 11734711+1	Heterogeneous job component

JOB_ID = re.compile(
    r"[0-9]+(?:_(?:[0-9]+|\[[0-9,:%-]+\]))?(?:\+[0-9]+)?"
    r"(?:\.(?:[0-9]+|batch|extern|interactive)(?:\+[0-9]+)?)?"
)

# to handle the error message valueerror 
class SacctFormatError(ValueError):
    #An export is empty or contains a malformed row
    pass




@dataclass(frozen=True, repr=False)
class JobRecord:
    #     Each JobRecord corresponds to one accounting row.
    # Timestamps are kept in the clock time provided by the Slurm export.

    line_number: int
    job_id_raw: str
    user: str | None
    account: str
    state: str
    submit: datetime | None
    start: datetime | None
    end: datetime | None
    alloc_cpus: int | None
    elapsed_seconds: int | None
    cluster: str
    job_id: str | None = None

    #     def is_step(self): Defines the function.
    # -> Indicates the expected return type.
    # bool Boolean, meaning True or False.
    # return "." in self.job_id_raw Checks whether the job ID contains a period.

    @property
    def is_step(self) -> bool:
        return "." in self.job_id_raw


# checks whether a string represents a missing value in slurm accounting data. If it does the function returns None. Otherwise it returns the original string.

def _optional(value: str) -> str | None:
    return None if value.casefold() in MISSING else value




# checks whether a value from  Slurm accounting file is a valid timestamp and converts it from a string into a Python datetime object.

def _timestamp(value: str, column: str) -> datetime | None:
    if _optional(value) is None:
        return None
    if TIMESTAMP.fullmatch(value):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise SacctFormatError(f"{column} must be a valid YYYY-MM-DDTHH:MM:SS timestamp")


# checks whether a value from  Slurm accounting file is a valid nonnegative integer (0, 1, 2, 3, ...) and converts it from a string into a Python integer.

def _integer(value: str, column: str) -> int | None:
    if _optional(value) is None:
        return None
    if INTEGER.fullmatch(value):
        try:
            return int(value)
        except ValueError:
            pass
    raise SacctFormatError(f"{column} must be a nonnegative integer")


# main function that reads and validates Slurm accounting records from october_jobs.txt.

#  _optional(), _timestamp(), _integer(), JobRecord
# all used in here 


# txt file contains 132,844 rows. The purpose of parse_sacct() is to read each row, check whether its data is valid, convert it into a JobRecord object, and return those records one by one.

def parse_sacct(lines: Iterable[str]) -> Iterator[JobRecord]:
   
    found = False
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        fields = [value.strip() for value in line.rstrip("\r\n").split("|")]
        if len(fields) not in (len(COLUMNS), len(REPORT_COLUMNS)):
            raise SacctFormatError(
                f"line {line_number}: expected {len(COLUMNS)} or {len(REPORT_COLUMNS)} pipe-delimited fields, "
                f"got {len(fields)}"
            )
        job_id, user, account, state, submit, start, end, cpus, elapsed, cluster = fields[:len(COLUMNS)]
        job_id_display = fields[-1] if len(fields) == len(REPORT_COLUMNS) else None
        try:
            if not JOB_ID.fullmatch(job_id):
                raise SacctFormatError("invalid JobIDRaw")
            if job_id_display is not None and not JOB_ID.fullmatch(job_id_display):
                raise SacctFormatError("invalid JobID")
            for column, value in (("Account", account), ("State", state), ("Cluster", cluster)):
                if _optional(value) is None:
                    raise SacctFormatError(f"{column} is required")
            record = JobRecord(
                line_number=line_number,
                job_id_raw=job_id,
                user=_optional(user),
                account=account,
                state=state,
                submit=_timestamp(submit, "Submit"),
                start=_timestamp(start, "Start"),
                end=_timestamp(end, "End"),
                alloc_cpus=_integer(cpus, "AllocCPUS"),
                elapsed_seconds=_integer(elapsed, "ElapsedRaw"),
                cluster=cluster,
                job_id=job_id_display,
            )
        except SacctFormatError as exc:
            raise SacctFormatError(f"line {line_number}: {exc}") from None
        found = True
        yield record
    if not found:
        raise SacctFormatError("no accounting records found in the saved export")

# opens october_jobs.txt file, reads its contents, and passes the lines to the parse_sacct() function 
def read_sacct(path: str | Path) -> Iterator[JobRecord]:
    
    with Path(path).open(encoding="utf-8") as source:
        yield from parse_sacct(source)



# Take a file path from the terminal, validate every accounting record, and report how many records were successfully validated.

def main() -> None:
    parser = argparse.ArgumentParser(description="Validate a saved sacct export.")
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        count = sum(1 for _ in read_sacct(args.path))
    except (OSError, UnicodeError, SacctFormatError) as exc:
        parser.exit(1, f"sacct validation failed: {exc}\n")
    print(f"Validated {count:,} accounting records.")


if __name__ == "__main__":
    main()
