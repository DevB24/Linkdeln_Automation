"""
Command line for the candidate sourcing agent.

    python -m linkedin_scraper.sourcing help
    python -m linkedin_scraper.sourcing setup --jd jd.txt --location Ahmedabad --seniority senior
    python -m linkedin_scraper.sourcing search
    python -m linkedin_scraper.sourcing score --candidates candidates.csv
    python -m linkedin_scraper.sourcing status --set "Asha K=Contacted"
"""

import argparse
import asyncio
import logging
import sys
from datetime import date
from pathlib import Path
from typing import List, Optional

from ..core.browser import BrowserManager
from .agent import SourcingAgent, SourcingReport, iter_follow_ups
from .candidates import load_candidates
from .config import SourcingConfig
from .llm import LLMClient
from .requirement import load_requirement, parse_requirement, save_requirement
from .tracker import STATUS_FLOW, CandidateTracker

HELP_TEXT = """
Candidate Sourcing Assistant - quick reference

Commands:
  setup   Read the job description, save the hiring requirement and build the LinkedIn search
          queries (1 AI call for both).
      python -m linkedin_scraper.sourcing setup --jd jd.txt --location Ahmedabad --seniority senior
  search  Run the saved queries on LinkedIn, open the top profiles, score everyone found
          (1 AI call for the whole list) and update the tracker.
      python -m linkedin_scraper.sourcing search
  score   Score your own candidate list instead (1 AI call for the whole list).
      python -m linkedin_scraper.sourcing score --candidates candidates.csv
  status  Track outreach and follow-ups.
      python -m linkedin_scraper.sourcing status --set "Asha K=Contacted"
  help    Show this text.

LinkedIn search needs a saved session (python samples/create_session.py) from an established
account with connections; LinkedIn hides out-of-network results from new accounts. Searches are
slow and capped per run, and stop on any checkpoint, CAPTCHA or search limit. Automated use of
LinkedIn breaks its terms and can get the account restricted.

Candidate list: a .csv or .xlsx file with one row per candidate. Only Name is required.
  Columns: Name, Profile URL, Designation, Company, Location, Experience (years), Skills,
  Summary, Education, Open to Work, Source. Example: samples/candidates.csv

AI calls use the Azure OpenAI deployment (or OpenAI) set in .env. Without an AI key, or with
--no-llm, keyword rules are used and no AI calls are made.
""".strip()

AVAILABILITY = {
    "any": "Any matching profile",
    "open-to-work": "Open to Work only",
    "immediate": "Immediate joiners (<= 30 days)",
}


def _split(values: Optional[List[str]]) -> List[str]:
    return [part.strip() for value in values or [] for part in value.split(",") if part.strip()]


def _truncate(text: Optional[str], width: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _read_jd(args: argparse.Namespace) -> str:
    if args.jd_text:
        return args.jd_text
    if args.jd == "-":
        return sys.stdin.read()
    path = Path(args.jd)
    if path.suffix.lower() in (".pdf", ".docx", ".doc"):
        raise SystemExit("Save the job description as a .txt file (or pass --jd-text) and try again.")
    return path.read_text(encoding="utf-8")


def _config(args: argparse.Namespace) -> SourcingConfig:
    config = SourcingConfig(data_dir=args.data_dir)
    for name in ("session_file", "headless", "max_candidates", "max_search_pages", "pages_per_query",
                 "enrich_limit", "debug_html"):
        value = getattr(args, name, None)
        if value is not None:
            setattr(config, name, value)
    return config


def _llm(args: argparse.Namespace) -> Optional[LLMClient]:
    if getattr(args, "no_llm", False):
        return None
    llm = LLMClient.from_env()
    if llm:
        print(f"AI model: {llm.model} ({llm.provider})")
    else:
        print("AI model: not configured (see .env.example), using keyword rules")
    return llm


def cmd_setup(args: argparse.Namespace) -> int:
    config = _config(args)
    requirement = parse_requirement(
        _read_jd(args),
        llm=_llm(args),
        candidate_locations=_split(args.location),
        seniority=args.seniority,
        background=args.background,
        availability=AVAILABILITY[args.availability],
        exclude_companies=_split(args.exclude_companies),
        deal_breakers=_split(args.deal_breakers),
        job_title=args.title,
    )
    save_requirement(requirement, config.requirement_path)
    print("\nHiring requirement\n" + "-" * 60)
    print(requirement.summary())
    print("-" * 60)
    print(f"Saved to {config.requirement_path}. Edit that file to adjust; search and score reuse it.")
    return 0


def _print_results(report: SourcingReport) -> None:
    candidates = report.candidates
    if not candidates:
        print("\nNo candidates found.")
        return
    header = (f"{'#':>2}  {'Candidate':<24} {'Designation':<42} {'Company':<20} {'Location':<22} "
              f"{'Exp':>4}  {'Open to Work':<12} {'Fit':>4}  Profile URL")
    print("\n" + header)
    print("-" * len(header))
    for number, c in enumerate(candidates, 1):
        exp = f"{c.years_experience:g}" if c.years_experience is not None else "N/A"
        print(
            f"{number:>2}  {_truncate(c.name, 24):<24} {_truncate(c.designation, 42):<42} "
            f"{_truncate(c.company or 'N/A', 20):<20} {_truncate(c.location or 'N/A', 22):<22} "
            f"{exp:>4}  {c.open_to_work:<12} {c.fit.percent:>3}%  {c.profile_url or 'N/A'}"
        )

    print("\nWhy they fit:")
    for number, c in enumerate(candidates, 1):
        flag = " ⚠️ STRETCH" if c.fit.percent < 60 else ""
        evidence = f" Open to Work: {c.open_to_work} ({c.open_to_work_evidence})." if c.open_to_work_evidence else ""
        print(f"{number:>2}. {c.name} — {c.fit.percent}% {c.fit.label}{flag}: {c.fit.reason.rstrip('.')}.{evidence}")


def cmd_score(args: argparse.Namespace) -> int:
    config = _config(args)
    if not config.requirement_path.exists():
        print(f"No hiring requirement at {config.requirement_path}. Run the setup command first.")
        return 2
    try:
        candidates = load_candidates(args.candidates)
    except (OSError, ValueError) as e:
        print(f"Could not read the candidate list: {e}")
        return 2
    if not candidates:
        print(f"No candidates in {args.candidates}. Add one row per candidate with at least a Name column.")
        return 2

    requirement = load_requirement(config.requirement_path)
    llm = _llm(args)
    tracker = CandidateTracker(config.tracker_path)
    print(
        f"Scoring {len(candidates)} candidates for {requirement.job_title} "
        + ("in 1 AI call..." if llm else "with keyword rules (no AI calls)...")
    )
    report = SourcingAgent(requirement, config, llm=llm, tracker=tracker).run(candidates)

    _print_results(report)
    if report.skipped_excluded:
        print(f"\nSkipped {report.skipped_excluded} candidates at excluded companies.")
    if report.tracker_path:
        print(f"\nTracker: {report.tracker_path} ({report.new_in_tracker} new)")
    reminders = list(iter_follow_ups(tracker))
    if reminders:
        print("\nFollow-ups due:")
        for line in reminders:
            print(f"- {line}")
    return 0


async def _run_search(args: argparse.Namespace) -> int:
    config = _config(args)
    if not config.requirement_path.exists():
        print(f"No hiring requirement at {config.requirement_path}. Run the setup command first.")
        return 2
    if not Path(config.session_file).exists():
        print(f"No LinkedIn session at {config.session_file}. Run: python samples/create_session.py")
        return 2

    requirement = load_requirement(config.requirement_path)
    llm = _llm(args)
    tracker = CandidateTracker(config.tracker_path)
    print(f"Searching LinkedIn for: {requirement.job_title} | "
          f"{', '.join(requirement.candidate_locations) or 'any location'}")
    agent = SourcingAgent(requirement, config, llm=llm, tracker=tracker)
    async with BrowserManager(headless=config.headless) as browser:
        await browser.load_session(config.session_file)
        report = await agent.search(browser.page)

    _print_results(report)
    scored_by = "1 AI call" if llm and report.candidates else "keyword rules (no AI calls)"
    print(
        f"\nFound {len(report.candidates)} candidates from {report.pages_loaded} LinkedIn search pages; "
        f"opened {report.profiles_enriched} profiles; scored with {scored_by}."
    )
    skipped = [f"{count} {why}" for count, why in (
        (report.skipped_known, "already in the tracker"),
        (report.skipped_location, "outside the target cities"),
        (report.skipped_excluded, "at excluded companies"),
    ) if count]
    if skipped:
        print(f"Skipped: {'; '.join(skipped)}.")
    if report.tracker_path:
        print(f"Tracker: {report.tracker_path} ({report.new_in_tracker} new)")
    if report.stopped_reason:
        print(report.stopped_reason)
    reminders = list(iter_follow_ups(tracker))
    if reminders:
        print("\nFollow-ups due:")
        for line in reminders:
            print(f"- {line}")
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    return asyncio.run(_run_search(args))


def cmd_status(args: argparse.Namespace) -> int:
    config = _config(args)
    if not config.tracker_path.exists():
        print(f"No tracker at {config.tracker_path}. Run the search or score command first.")
        return 2
    tracker = CandidateTracker(config.tracker_path)

    updates = []
    for item in args.set or []:
        key, sep, status = item.rpartition("=")
        if not sep or not key.strip():
            print(f"Skipped '{item}': use \"Name or profile URL=Status\".")
            continue
        try:
            row = tracker.update_status(key, status, note=args.note)
            updates.append(f"{row.get('Candidate')} → {row['Status']}")
        except (LookupError, ValueError) as e:
            print(f"Skipped '{item}': {e}")
    saved_to = tracker.save() if updates else tracker.path

    print(f"\nOUTREACH STATUS — {date.today():%d %b %Y}")
    if updates:
        print("\nUPDATES:")
        for line in updates:
            print(f"  {line}")
    reminders = list(iter_follow_ups(tracker))
    print("\nFOLLOW-UPS DUE:" if reminders else "\nNo follow-ups due.")
    for line in reminders:
        print(f"  - {line}")
    stats = tracker.stats()
    rate = f" ({100 * stats['replied'] // stats['contacted']}%)" if stats["contacted"] else ""
    print(
        f"\nSTATS: Sourced {stats['sourced']} | Contacted {stats['contacted']} | Replied {stats['replied']}{rate} | "
        f"Interested {stats['interested']} | Declined {stats['declined']} | No response {stats['no_response']}"
    )
    if updates:
        print(f"Tracker: {saved_to}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m linkedin_scraper.sourcing", description="Candidate sourcing agent")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show detailed logs")
    sub = parser.add_subparsers(dest="command")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default="sourcing_data", help="Folder for requirement.json and the tracker")

    sub.add_parser("help", help="Show the quick reference")

    setup = sub.add_parser("setup", parents=[common], help="Read a JD and save the hiring requirement")
    source = setup.add_mutually_exclusive_group(required=True)
    source.add_argument("--jd", help="Path to the job description (.txt/.md), or - for stdin")
    source.add_argument("--jd-text", help="Job description text")
    setup.add_argument("--location", action="append", help="Candidate city, e.g. Ahmedabad (comma-separated or repeated)")
    setup.add_argument("--seniority", choices=["fresher", "junior", "mid", "senior", "lead"])
    setup.add_argument("--background", default="Any", help="Product-based, Service-based, Startup, MNC or Any")
    setup.add_argument("--availability", choices=sorted(AVAILABILITY), default="any")
    setup.add_argument("--exclude-companies", action="append", help="Companies to skip (no-poach list)")
    setup.add_argument("--deal-breakers", action="append", help="Deal-breakers to keep in mind")
    setup.add_argument("--title", help="Override the job title read from the JD")
    setup.add_argument("--no-llm", action="store_true", help="Use keyword rules even if an AI model is configured")

    score = sub.add_parser("score", parents=[common], help="Score your candidate list and update the tracker")
    score.add_argument("--candidates", required=True, help="Candidate list (.csv or .xlsx), one row per candidate")
    score.add_argument("--no-llm", action="store_true", help="Use keyword rules even if an AI model is configured")

    search = sub.add_parser("search", parents=[common], help="Search LinkedIn, open profiles, score and track")
    search.add_argument("--session", dest="session_file", help="LinkedIn session file (default linkedin_session.json)")
    search.add_argument("--max", dest="max_candidates", type=int, help="Maximum candidates per run (default 25)")
    search.add_argument("--max-pages", dest="max_search_pages", type=int, help="Search result pages per run (default 10)")
    search.add_argument("--pages-per-query", type=int, help="Result pages per query (default 2)")
    search.add_argument("--enrich", dest="enrich_limit", type=int, help="Profiles to open per run (default 20)")
    search.add_argument("--headless", action="store_true", default=None, help="Hide the browser (LinkedIn may block it)")
    search.add_argument("--no-llm", action="store_true", help="Use keyword rules even if an AI model is configured")
    search.add_argument("--debug-html", action="store_true", default=None, help="Save page HTML when no results parse")

    status = sub.add_parser("status", parents=[common], help="Update and review outreach status")
    status.add_argument("--set", action="append", metavar="NAME=STATUS",
                        help=f"Status: {', '.join(STATUS_FLOW)}")
    status.add_argument("--note", help="Note added to each updated candidate")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(message)s")
    logging.getLogger("linkedin_scraper.sourcing").setLevel(logging.INFO)

    if args.command in (None, "help"):
        print(HELP_TEXT)
        return 0
    commands = {"setup": cmd_setup, "search": cmd_search, "score": cmd_score, "status": cmd_status}
    return commands[args.command](args)
