"""Fetch official US FOMC statement dates and BLS CPI release dates (2021-2026).

Sources (all free, official government pages):
- Federal Reserve: https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
- U.S. BLS archive: https://www.bls.gov/bls/news-release/cpi.htm
- U.S. BLS schedule: https://www.bls.gov/schedule/news_release/cpi.htm
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import pandas as pd
import requests

from src.config import ROOT_DIR

FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BLS_CPI_ARCHIVE_URL = "https://www.bls.gov/bls/news-release/cpi.htm"
BLS_CPI_SCHEDULE_URL = "https://www.bls.gov/schedule/news_release/cpi.htm"

REF_DIR = ROOT_DIR / "reference"
MACRO_CSV = REF_DIR / "macro_events.csv"

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) coindcx-btc-option-signal-bot/0.1"}
_MON_ABBR = {
    "Jan.": 1, "Feb.": 2, "Mar.": 3, "Apr.": 4, "May": 5, "Jun.": 6,
    "Jul.": 7, "Aug.": 8, "Sep.": 9, "Oct.": 10, "Nov.": 11, "Dec.": 12,
    "June": 6, "July": 7, "Sept.": 9,
}


def fetch_fomc_dates(start_year: int = 2021, end_year: int = 2026, session: requests.Session | None = None) -> list[dict[str, str]]:
    sess = session or requests.Session()
    r = sess.get(FOMC_URL, headers=_UA, timeout=20)
    r.raise_for_status()
    # Restrict strictly to official scheduled/rate-decision FOMC meeting rows (excludes policy-strategy updates like 2025-08-22).
    chunks = r.text.split('class="fomc-meeting')
    raw_dates: set[str] = set()
    for ch in chunks[1:]:
        if "<strong>Statement:</strong>" in ch and "notation vote" not in ch.lower():
            for ds in re.findall(r"monetary(\d{8})a\.htm", ch):
                raw_dates.add(ds)
    rows: list[dict[str, str]] = []
    for ds in sorted(raw_dates):
        d = dt.datetime.strptime(ds, "%Y%m%d").date()
        if start_year <= d.year <= end_year:
            rows.append(
                {
                    "event_date": d.isoformat(),
                    "event_type": "FOMC",
                    "release_time_utc_approx": "19:00",  # 2:00 PM ET (18:00 UTC during EDT, 19:00 UTC during EST)
                    "source_url": f"https://www.federalreserve.gov/newsevents/pressreleases/monetary{ds}a.htm",
                }
            )
    return rows


def fetch_cpi_dates(start_year: int = 2021, end_year: int = 2026, session: requests.Session | None = None) -> list[dict[str, str]]:
    sess = session or requests.Session()
    dates: dict[dt.date, str] = {}

    r_arch = sess.get(BLS_CPI_ARCHIVE_URL, headers=_UA, timeout=20)
    r_arch.raise_for_status()
    for mm, dd, yyyy in re.findall(r"cpi_(\d{2})(\d{2})(\d{4})\.htm", r_arch.text):
        d = dt.date(int(yyyy), int(mm), int(dd))
        if start_year <= d.year <= end_year:
            dates[d] = f"https://www.bls.gov/news.release/archives/cpi_{mm}{dd}{yyyy}.htm"

    r_sched = sess.get(BLS_CPI_SCHEDULE_URL, headers=_UA, timeout=20)
    r_sched.raise_for_status()
    for mon, dd, yyyy in re.findall(
        r"(Jan\.|Feb\.|Mar\.|Apr\.|May|Jun\.|June|Jul\.|July|Aug\.|Sep\.|Sept\.|Oct\.|Nov\.|Dec\.)\s+(\d{1,2}),\s+(20\d{2})",
        r_sched.text,
    ):
        d = dt.date(int(yyyy), _MON_ABBR[mon], int(dd))
        if start_year <= d.year <= end_year and d not in dates:
            dates[d] = BLS_CPI_SCHEDULE_URL

    return [
        {
            "event_date": d.isoformat(),
            "event_type": "CPI",
            "release_time_utc_approx": "13:30",  # 8:30 AM ET (12:30 UTC during EDT, 13:30 UTC during EST)
            "source_url": src,
        }
        for d, src in sorted(dates.items())
    ]


def build_macro_calendar(out_path: Path = MACRO_CSV, start_year: int = 2021, end_year: int = 2026) -> pd.DataFrame:
    REF_DIR.mkdir(parents=True, exist_ok=True)
    sess = requests.Session()
    rows = fetch_fomc_dates(start_year, end_year, sess) + fetch_cpi_dates(start_year, end_year, sess)
    df = pd.DataFrame(rows).drop_duplicates(subset=["event_date", "event_type"])
    df = df.sort_values(["event_date", "event_type"]).reset_index(drop=True)
    df.to_csv(out_path, index=False)
    return df


if __name__ == "__main__":
    cal = build_macro_calendar()
    print(f"Wrote {len(cal)} macro events to {MACRO_CSV}")
    print(cal.groupby([cal["event_date"].str[:4], "event_type"]).size().unstack(fill_value=0))
    print("\nFOMC count:", (cal["event_type"] == "FOMC").sum(), "| CPI count:", (cal["event_type"] == "CPI").sum())
