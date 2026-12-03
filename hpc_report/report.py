# Build standalone HTML reports and run the retrieval-to-report workflow.


from __future__ import annotations
import argparse
from datetime import datetime
from fractions import Fraction
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from .analysis import (
    CSU_ALPINE, CURC_ALPINE, SLURM_BILLING, BillingMetrics, SubmissionMetrics,
    analyze, summarize_billing,
)
from .sources import (
    DATA_DIR, AccountingRequest, Exports, RetrievalError, load_saved, month_bounds, retrieve_alpine,
)

REPORT_DIR = DATA_DIR.parent / "reports"


def number(value: int | Fraction | None) -> str:
    if value is None:
        return "Unavailable"
    if value.denominator == 1:
        return f"{value.numerator:,}"
    return f"{float(value):,.4f}".rstrip("0").rstrip(".")


def chart_table(rows: tuple, label: str, unit: str) -> str:
    if not rows:
        return "<p>No rows to display.</p>"
    maximum = max(value for _, value in rows) or 1
    body = []
    for name, value in rows:
        body.append(
            f'<tr><th scope="row">{escape(name)}</th><td class="num">{number(value)}</td>'
            f'<td class="bar"><meter aria-hidden="true" min="0" max="1" value="{float(value / maximum):.8f}">'
            '</meter></td></tr>'
        )
    return (
        f'<table><thead><tr><th scope="col">{escape(label)}</th><th scope="col" class="num">{escape(unit)}</th>'
        '<th scope="col">Bar</th></tr></thead><tbody>' + "".join(body) + "</tbody></table>"
    )


def section(key: str, title: str, content: str) -> str:
    return f'<section id="{key}"><h2>{escape(title)}</h2>{content}</section>'


def render_reports(
    request: AccountingRequest, jobs: SubmissionMetrics, billing: BillingMetrics,
    threshold: Fraction, history: tuple[tuple[str, Fraction], ...],
    *, generated: str, anonymize: bool = True,
) -> tuple[str, str]:
    month = month_bounds(request.month)[0].strftime("%B %Y")
    css = Path(__file__).with_name("report.css").read_text(encoding="utf-8")
    aliases = {
        name: f"User {rank:02d}" for rank, (name, _) in enumerate(billing.rankings or (), 1)
    }

    def user_table(rows, note, empty):
        if rows is None:
            return f'<p class="notice">{escape(note)}</p>'
        if not rows:
            return f"<p>{escape(empty)}</p>"
        names = tuple((aliases[name] if anonymize else name, value) for name, value in rows)
        info = f'<p class="note">{escape(note)}</p>' if note else ""
        return chart_table(names, "User", "SUs") + info

    cards = "".join(
        f"<div><dt>{label}</dt><dd>{number(value)}</dd></div>"
        for label, value in (
            ("Monthly SUs", billing.total), ("Observed submissions", jobs.count),
            ("Observed active users", jobs.active_users),
            ("Users above threshold", None if billing.above is None else len(billing.above)),
        )
    )
    coverage = "".join(f"<li>{escape(note)}</li>" for note in jobs.notes)
    overview = f'<dl class="cards">{cards}</dl><p class="note">{escape(billing.total_note)}</p>'
    top = section("top", "Top 10 users by SUs", user_table(
        None if billing.rankings is None else billing.rankings[:10],
        billing.ranking_note, "No users with recorded usage."
    ))
    above = section("threshold", f"Users above {number(threshold)} SUs", user_table(
        billing.above, billing.threshold_note, "No users exceeded the threshold."
    ))
    status = section("status", "Job status distribution", chart_table(jobs.states, "Recorded status", "Submissions"))
    methods = section(
        "methods", "Sources and definitions",
        "<ul>" + coverage + "</ul>"
        "<p><strong>Jobs and active users.</strong> The earliest available <code>Submit</code> places each job in "
        "the half-open calendar month. Steps are excluded. Arrays and heterogeneous components are grouped "
        "when the export supplies their IDs. Active users are distinct submitters across all states.</p>"
        "<p><strong>Status.</strong> The distribution uses the latest recorded attempt for each member. "
        "A submission is mixed when member states disagree. States reflect the export, which may have been "
        "captured after month-end.</p>"
        "<p><strong>Service units.</strong> The allocation total comes from the account rollup in "
        "<code>sreport AccountUtilizationByUser</code>. User tables use the same month's per-user rows "
        "and apply a strict threshold. Slurm allocates usage to the accounting window, including jobs "
        "spanning its boundaries. For Alpine, one weighted billing hour is one SU. We divide billing seconds "
        "by 3,600 and retain whole-hour precision for legacy exports.</p>"
        f'<p><a href="{CSU_ALPINE}">CSU Alpine allocation guidance</a> · '
        f'<a href="{CURC_ALPINE}">CURC Alpine billing weights</a> · '
        f'<a href="{SLURM_BILLING}">Slurm sreport documentation</a></p>'
    )
    historical = section(
        "history", "Historical usage",
        chart_table(history, "Month", "SUs") if len(history) >= 2
        else "<p>A historical chart is available when validated billing totals exist for at least two months.</p>"
    )

    def document(title, content, compact):
        container = ' class="summary"' if compact else ""
        return (
            f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{escape(title)} · {escape(month)}</title><style>{css}</style></head>'
            f'<body><main{container}><header><h1>{escape(title)}</h1>'
            f'<p><strong>{escape(month)}</strong> · {escape(request.cluster)} · {escape(request.account)}</p>'
            f'<p>Generated {escape(generated)}</p></header>{content}</main></body></html>\n'
        )

    summary = document("HPC usage summary", overview + status + f'<div class="grid">{top}{above}</div>' + methods, True)
    nav = (
        '<nav aria-label="Report sections"><a href="#top">Top users</a><a href="#threshold">Threshold</a>'
        '<a href="#status">Job status</a><a href="#history">Historical usage</a>'
        '<a href="#methods">Methods</a></nav>'
    )
    detailed = document("Monthly HPC usage report", nav + overview + top + above + status + historical + methods, False)
    return summary, detailed


def write_reports(output_dir: Path, month: str, content: tuple[str, str]) -> tuple[Path, Path]:
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    summary = output_dir / f"summary_{month}.html"
    detailed = output_dir / f"monthly_report_{month}.html"
    for path, html in zip((summary, detailed), content):
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output_dir, delete=False) as file:
            temp = Path(file.name)
            try:
                file.write(html)
                file.close()
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
    return summary, detailed


def saved_history(request: AccountingRequest, data_dir: Path, threshold: Fraction, total: Fraction | None):
    result = {request.month: total} if total is not None else {}
    root = data_dir / request.cluster / request.account
    if not root.is_dir():
        return tuple(result.items())
    for directory in root.iterdir():
        if not directory.is_dir() or directory.name >= request.month:
            continue
        try:
            past = AccountingRequest(request.cluster, request.account, directory.name)
            saved = load_saved(past, data_dir=data_dir)
            billing = summarize_billing(saved, past, threshold)
        except (ValueError, OSError, RetrievalError):
            continue
        if billing.total is not None:
            result[past.month] = billing.total
    return tuple(sorted(result.items()))


def main():
    parser = argparse.ArgumentParser(description="Generate the monthly HPC summary and detailed report.")
    parser.add_argument("mode", choices=("alpine", "local"))
    parser.add_argument("--month", required=True)
    parser.add_argument("--account", default="csu-general")
    parser.add_argument("--cluster", default="alpine")
    parser.add_argument("--threshold", default="40000", help="Strict monthly SU cutoff")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--output-dir", type=Path, default=REPORT_DIR)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--sacct-file", type=Path)
    parser.add_argument("--sreport-file", type=Path)
    parser.add_argument("--show-usernames", action="store_true", help="Include usernames in private reports")
    args = parser.parse_args()
    try:
        request = AccountingRequest(args.cluster, args.account, args.month)
        threshold = Fraction(args.threshold)
        if threshold < 0:
            raise ValueError("threshold must be nonnegative")
    except (ValueError, ZeroDivisionError) as exc:
        parser.error(str(exc))
    if (args.sacct_file is None) != (args.sreport_file is None):
        parser.error("provide both saved file paths")
    if args.mode == "alpine" and args.sacct_file is not None:
        parser.error("file overrides are for local mode")
    if args.mode == "local" and args.refresh:
        parser.error("--refresh is for Alpine mode")
    try:
        if args.mode == "alpine":
            exports = retrieve_alpine(request, data_dir=args.data_dir, refresh=args.refresh)
        else:
            files = Exports(args.sacct_file, args.sreport_file) if args.sacct_file is not None else None
            exports = load_saved(request, data_dir=args.data_dir, files=files)
        jobs, billing = analyze(exports, request, threshold)
        history = saved_history(request, args.data_dir, threshold, billing.total)
        generated = datetime.now(ZoneInfo("America/Denver")).date().isoformat()
        content = render_reports(request, jobs, billing, threshold, history,
                                 generated=generated, anonymize=not args.show_usernames)
        for path in write_reports(args.output_dir, request.month, content):
            print(path)
    except (OSError, UnicodeError, RetrievalError) as exc:
        parser.exit(1, f"Report generation failed: {exc}\n")


if __name__ == "__main__":
    main()
