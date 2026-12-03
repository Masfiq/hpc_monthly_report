# Derive allocation metrics from validated exports.


from __future__ import annotations
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from fractions import Fraction
from itertools import islice
from pathlib import Path
import re
from typing import Iterable

from .sacct import JobRecord, read_sacct
from .sources import AccountingRequest, ValidatedExports, month_bounds

CSU_ALPINE = "https://www.research.colostate.edu/rit/get-started-with-alpine/"
CURC_ALPINE = "https://curc.readthedocs.io/en/latest/clusters/alpine/alpine-hardware.html"
SLURM_BILLING = "https://slurm.schedmd.com/sreport.html"


@dataclass(frozen=True)
class SubmissionMetrics:
    count: int
    active_users: int
    states: tuple[tuple[str, int], ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class BillingMetrics:
    total: Fraction | None
    rankings: tuple[tuple[str, Fraction], ...] | None
    above: tuple[tuple[str, Fraction], ...] | None
    total_note: str
    ranking_note: str
    threshold_note: str


def summarize_jobs(records: Iterable[JobRecord], request: AccountingRequest) -> SubmissionMetrics:
    first, following = month_bounds(request.month)
    start, end = datetime.combine(first, time.min), datetime.combine(following, time.min)
    groups: dict[str, list[JobRecord]] = {}
    legacy = False
    for job in records:
        if job.cluster != request.cluster or job.account != request.account:
            continue
        display_id = job.job_id or job.job_id_raw
        if job.is_step or "." in display_id:
            continue
        legacy |= job.job_id is None
        base = re.split(r"[_+]", display_id, maxsplit=1)[0]
        groups.setdefault(base, []).append(job)

    users: set[str] = set()
    states: Counter[str] = Counter()
    missing_submit = missing_user = conflicting_user = 0
    for jobs in groups.values():
        known = [job for job in jobs if job.submit is not None]
        if len(known) != len(jobs):
            missing_submit += 1
        if not known or not start <= min(job.submit for job in known) < end:
            continue

        identities = {job.user for job in jobs if job.user}
        if len(identities) == 1:
            users.update(identities)
        elif not identities:
            missing_user += 1
        else:
            conflicting_user += 1

        # Keep the latest attempt per task or component, independent of row order.
        # Report mixed outcomes when the latest member states disagree.
        attempts: dict[str, tuple[datetime, set[str]]] = {}
        for job in known:
            member = job.job_id or job.job_id_raw
            state = job.state.split()[0].rstrip("+")
            previous = attempts.get(member)
            if previous is None or job.submit > previous[0]:
                attempts[member] = (job.submit, {state})
            elif job.submit == previous[0]:
                previous[1].add(state)
        outcomes = set().union(*(outcome for _, outcome in attempts.values()))
        states[next(iter(outcomes)) if len(outcomes) == 1 else "MIXED"] += 1

    notes = [
        "Counts cover the saved accounting records. Slurm time-window queries can omit jobs that never became eligible."
    ]
    if legacy:
        notes.append("Provisional counts. This export lacks array-aware JobID and requeue history. "
                     "An array may appear as several submissions, and requeues may obscure the original submit time.")
    else:
        notes.append("The earliest available submit timestamp is used. Requeue history outside the export may be missing.")
    if missing_submit:
        notes.append(f"{missing_submit:,} job groups have missing submit timestamps, so their month may be uncertain.")
    if missing_user or conflicting_user:
        notes.append(f"{missing_user + conflicting_user:,} in-month groups have missing or conflicting user identities.")
    return SubmissionMetrics(sum(states.values()), len(users), tuple(sorted(states.items(), key=lambda x: (-x[1], x[0]))), tuple(notes))


def _billing_rows(path: Path, legacy: bool, request: AccountingRequest):
    with path.open(encoding="utf-8") as source:
        lines = (line.strip() for line in source if line.strip())
        if legacy:
            header = list(islice(lines, 6))
            if len(header) != 6:
                return
            start, end = month_bounds(request.month)
            first = f"{start}T00:00:00"
            last = f"{end - timedelta(days=1)}T23:59:59"
            if f"{first} - {last} (" not in header[1]:
                return
        for line in lines:
            if legacy:
                cluster, account, *identity, _, used = line.split()
                login = identity[0] if identity else ""
            else:
                cluster, account, login, _, used = (value.strip() for value in line.split("|"))
            if cluster == request.cluster and account == request.account:
                yield login, int(used)


def summarize_billing(exports: ValidatedExports, request: AccountingRequest, threshold: Fraction) -> BillingMetrics:
    if request.cluster != "alpine":
        reason = "The billing-to-SU conversion is verified for Alpine only."
        return BillingMetrics(None, None, None, reason, reason, reason)
    legacy = exports.billing_format == "legacy billing hours"
    divisor = 1 if legacy else 3600
    totals: set[int] = set()
    by_user: dict[str, set[int]] = {}
    for login, value in _billing_rows(exports.files.billing, legacy, request):
        if login:
            by_user.setdefault(login, set()).add(value)
        else:
            totals.add(value)

    total = Fraction(next(iter(totals)), divisor) if len(totals) == 1 else None
    total_note = "Slurm account rollup, at whole-hour precision." if legacy else "Slurm account rollup, converted from billing seconds."
    if total is None:
        total_note = "A unique account rollup for the requested window could not be verified."
    if not by_user:
        reason = "No per-user billing rows could be verified for the requested window."
    elif any(login.endswith("+") for login in by_user):
        reason = "The saved display report truncates login names. A fresh pipe-delimited export is required."
    elif any(len(values) != 1 for values in by_user.values()):
        reason = "Conflicting billing rows for the same user prevent a verified ranking."
    else:
        ranked = tuple(sorted(
            ((login, Fraction(next(iter(values)), divisor)) for login, values in by_user.items()),
            key=lambda row: (-row[1], row[0]),
        ))
        if legacy:
            return BillingMetrics(total, ranked, None, total_note, "Ranked using values at whole-hour precision.",
                                  "Whole-hour precision cannot establish every strict threshold comparison.")
        return BillingMetrics(total, ranked, tuple(row for row in ranked if row[1] > threshold), total_note, "", "")
    return BillingMetrics(total, None, None, total_note, reason, reason)


def analyze(exports: ValidatedExports, request: AccountingRequest, threshold: Fraction) -> tuple[SubmissionMetrics, BillingMetrics]:
    return summarize_jobs(read_sacct(exports.files.jobs), request), summarize_billing(exports, request, threshold)
