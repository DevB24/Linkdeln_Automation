#!/usr/bin/env python3
"""
Example: search LinkedIn for jobs from your saved preferences and save them, with links, to an Excel file.

Save your designations, locations and work types once:  python -m linkedin_scraper.job_search setup
Then run:  python samples/search_jobs_to_excel.py           (writes job_data/jobs.xlsx)
Options:   python samples/search_jobs_to_excel.py --help

It only searches (no applying) and needs no LinkedIn login. Running it again adds only new jobs.
"""
from linkedin_scraper.job_export import main

if __name__ == "__main__":
    raise SystemExit(main())
