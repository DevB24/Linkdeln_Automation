#!/usr/bin/env python3
"""
Example: score your own candidate list against a job description with the Python API.

Needs a jd.txt file and a candidate list such as samples/candidates.csv.
Set the Azure OpenAI settings (or LLM_API_KEY) in .env to use the AI model; see .env.example.
AI calls: one to read the JD and one to score the whole list.
"""
from pathlib import Path

from linkedin_scraper.sourcing import LLMClient, SourcingAgent, load_candidates, parse_requirement


def main():
    llm = LLMClient.from_env()
    requirement = parse_requirement(
        Path("jd.txt").read_text(encoding="utf-8"),
        llm=llm,
        candidate_locations=["Ahmedabad"],
        seniority="senior",
    )
    print(requirement.summary())

    candidates = load_candidates("samples/candidates.csv")
    report = SourcingAgent(requirement, llm=llm).run(candidates)

    for candidate in report.candidates:
        print(f"{candidate.fit.percent:>3}%  {candidate.name} | {candidate.designation} | {candidate.profile_url}")
    print(f"\nTracker: {report.tracker_path}")


if __name__ == "__main__":
    main()
