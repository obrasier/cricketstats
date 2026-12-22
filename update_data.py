from selectolax.parser import HTMLParser
from dateutil import parser
import pandas as pd
import numpy as np

import requests
import time
import pickle
from datetime import datetime, timedelta
import re
import os
import atexit
import sys

from teams import team_lookup, format_lookup, format_length, ambiguous_teams

cache_dir = os.getenv("STATSGURU_CACHE")
apify_token = os.getenv("APIFY_TOKEN")
# Set USE_FIREFOX=1 to fetch pages by driving a local Firefox (needs
# `pip install selenium`). Takes priority over APIFY_TOKEN.
use_firefox = os.getenv("USE_FIREFOX", "") not in ("", "0")
headings = [
    [
        "player",
        "team",
        "runs",
        "runs_txt",
        "not_out",
        "mins",
        "bf",
        "4s",
        "6s",
        "sr",
        "pos",
        "innings",
        "opposition",
        "ground",
        "start_date",
        "player_id",
        "match_id",
    ],
    [
        "player",
        "team",
        "overs",
        "maidens",
        "runs",
        "wickets",
        "bpo",
        "balls",
        "economy",
        "pos",
        "innings",
        "opposition",
        "ground",
        "start_date",
        "player_id",
        "match_id",
    ],
    [
        "team",
        "score",
        "runs",
        "overs",
        "bpo",
        "rpo",
        "lead",
        "all_out",
        "declared",
        "result",
        "innings",
        "opposition",
        "ground",
        "start_date",
        "match_id",
    ],
]
# team,score,runs,overs,balls_per_over,rpo,lead,innings,result,opposition,ground,start_date,all_out_flag,declared_flag

get_idx = {"batting": 0, "bowling": 1, "team": 2}

# Columns that identify an innings uniquely. Used to avoid appending rows we
# already have when re-scraping pages.
key_columns = {
    "batting": ["player_id", "innings", "match_id"],
    "bowling": ["player_id", "innings", "match_id"],
    "team": ["team", "innings", "match_id"],
}


def extract_player_team(player_raw):
    brackets = re.findall(r"\((.*?)\)", player_raw)
    player = player_raw[: player_raw.rfind("(")].strip()
    team_str = brackets[-1]
    team = team_lookup(team_str)
    return player, team


def bowling_data(values):
    if len(values) == 11:
        (
            player_raw,
            overs,
            bpo,
            maidens,
            runs,
            wickets,
            economy,
            innings,
            opp_raw,
            ground,
            start_date,
        ) = values
    else:
        (
            player_raw,
            overs,
            maidens,
            runs,
            wickets,
            economy,
            innings,
            opp_raw,
            ground,
            start_date,
        ) = values
        bpo = 6
    player, team = extract_player_team(player_raw)
    if "DNB" in overs or overs == "absent" or overs == "sub":
        overs = np.nan
        balls = np.nan
    else:
        overs_arr = overs.split(".")
        balls = int(overs_arr[0]) * int(bpo)
        if len(overs_arr) > 1:
            balls += int(overs_arr[1])

    opposition = team_lookup(opp_raw[2:])
    start_date = parser.parse(start_date)
    # pos is filled in by assign_positions once all rows are loaded
    pos = None
    page_values = [
        player,
        team,
        overs,
        maidens,
        runs,
        wickets,
        bpo,
        balls,
        economy,
        pos,
        innings,
        opposition,
        ground,
        start_date,
    ]
    return page_values


def batting_data(values):
    (
        player_raw,
        runs_txt,
        mins,
        bf,
        fours,
        sixes,
        sr,
        inns,
        opp_raw,
        ground,
        start_date,
    ) = values
    player, team = extract_player_team(player_raw)

    if "*" in runs_txt:
        not_out = True
        runs = int(runs_txt.replace("*", ""))
    elif (
        "DNB" in runs_txt
        or runs_txt == "absent"
        or runs_txt == "sub"
        or runs_txt == "CSUB"
    ):
        runs = np.nan
        not_out = True
    else:
        not_out = False
        runs = int(runs_txt)

    opposition = team_lookup(opp_raw[2:])
    start_date = parser.parse(start_date)
    # pos is filled in by assign_positions once all rows are loaded
    pos = None
    page_values = [
        player,
        team,
        runs,
        runs_txt,
        not_out,
        mins,
        bf,
        fours,
        sixes,
        sr,
        pos,
        inns,
        opposition,
        ground,
        start_date,
    ]
    return page_values


def team_data(values):
    if len(values) == 10:
        (
            team,
            score,
            overs,
            rpo,
            lead,
            inns,
            result,
            opposition,
            ground,
            start_date,
        ) = values
    elif len(values) == 9:
        team, score, overs, rpo, inns, result, opposition, ground, start_date = values
    overs = str(overs)
    overs_and_balls = overs.split("x")
    overs = overs_and_balls[0]

    bpo = 6
    if len(overs_and_balls) == 2:
        bpo = int(overs_and_balls[1])
    runs = score.split("/")[0]
    if runs == "DNB":
        runs = 0
    elif runs == "forfeited":
        runs = 0

    all_out = True
    if "/" in score or score == "DNB":
        all_out = False

    declared = False
    if score[-1] == "d":
        declared = True

    opposition = team_lookup(opposition[2:])
    start_date = parser.parse(start_date)

    if len(values) == 9:
        lead = np.nan
    page_values = [
        team_lookup(team),
        score,
        int(runs),
        overs,
        bpo,
        rpo,
        lead,
        all_out,
        declared,
        result,
        inns,
        opposition,
        ground,
        start_date,
    ]
    return page_values


def get_data(values, activity, f):
    if activity == "batting":
        page_values = batting_data(values)
    elif activity == "bowling":
        page_values = bowling_data(values)
    elif activity == "team":
        page_values = team_data(values)

    skipped = False
    start_date = parser.parse(values[-1])
    if "test" in f:
        offset_date = datetime.today() - timedelta(days=5)
    else:
        offset_date = datetime.today() - timedelta(days=1)
    if start_date >= offset_date:
        page_values = []
        skipped = True

    return page_values, skipped


def is_nan(val):
    # check if the value is NaN (np.isnan didn't work for varied input types)
    # yes, this is confusing.
    return val != val


def row_key(values, activity, columns):
    return tuple(str(values[columns.index(c)]) for c in key_columns[activity])


def assign_positions(df):
    # Batting order / bowling order within each innings, in the order Cricinfo
    # lists them. Computed over the whole frame so it doesn't depend on where
    # page boundaries fall. Group by team too, as innings is blank when a team
    # did not bat (TDNB).
    df["pos"] = (
        df.groupby(["match_id", "team", "innings"], sort=False, dropna=False).cumcount()
        + 1
    )
    return df


def resolve_ambiguous_teams(df):
    # Some player team codes are shared by two teams (e.g. CAM for Cambodia
    # and Cameroon). The other side's rows in the same match have this team
    # as their opposition, so use that when we can.
    rows = df["team"].isin(ambiguous_teams)
    if not rows.any():
        return df
    oppositions = df.groupby("match_id")["opposition"].agg(set)

    def resolve(row):
        candidates = oppositions.get(row["match_id"], set()) - {row["opposition"]}
        return candidates.pop() if len(candidates) == 1 else row["team"]

    df.loc[rows, "team"] = df.loc[rows].apply(resolve, axis=1)
    return df


def normalise(df, activity, data_types):
    before = len(df)
    df = df.drop_duplicates(subset=key_columns[activity], keep="first")
    df = df.reset_index(drop=True)
    if len(df) != before:
        print(f"Dropped {before - len(df)} duplicate rows")
    if activity != "team":
        df = resolve_ambiguous_teams(df)
        df = assign_positions(df)
    return df.astype(data_types)


def id_from_link(link):
    return re.search(r"(\d+)\.html", link.attributes["href"]).group(1)


def match_link(row, html):
    mouseover = row.css_first("td.padDD a").attributes["onmouseover"]
    engine_dd_id = re.search(r"engine-dd\d+", mouseover).group(0)
    return html.css_first(f"#{engine_dd_id} a[href*='/match/']")


def parse_page(html, activity, f):
    format_str = f"{f}_{activity}"
    skip_cache = False
    for table in html.css("table.engineTable"):
        # There are a few table.engineTable in the page. We want the one that has the match
        if table.select("caption").text_contains("Innings by innings list").any_matches:
            # results caption
            rows = table.css("tr.data1")
            parsed_rows = []
            page_size = 0
            for row in rows:
                values = [i.text() for i in row.css("td")]

                # if the only result in the table says "No records...", this means that we're
                # at a table with no results. We've queried too many tables, so just return
                # False
                if values[0] == "No records available to match this query":
                    return False, [], 0, True
                # filter out all the empty string values
                values = [x for x in values if x != ""]
                values = [x if x != "-" else np.nan for x in values]

                if len(values) != format_length[format_str] or is_nan(values[1]):
                    print(values)
                    continue

                row_values, skipped = get_data(values, activity, f)
                page_size = page_size + 1

                if skipped:
                    skip_cache = True

                if len(row_values) > 0:
                    if activity != "team":
                        row_values.append(f"p{id_from_link(row.css_first('a'))}")

                    row_values.append(f"m{id_from_link(match_link(row, html))}")
                    parsed_rows.append(row_values)

            key_pos = -2 if activity == "team" else -3
            parsed_rows = sorted(parsed_rows, key=lambda x: x[key_pos])
            # Return true to say that this page was parsed correctly
            return True, parsed_rows, page_size, skip_cache


def scrape_pages():
    for activity in (
        "batting",
        "bowling",
        "team",
    ):
        if activity == "batting":
            data_types = {
                "mins": "Int32",
                "bf": "Int32",
                "4s": "Int32",
                "6s": "Int32",
                "sr": float,
                "start_date": "datetime64[ns]",
            }
        elif activity == "bowling":
            data_types = {
                "maidens": "Int32",
                "runs": "Int32",
                "wickets": "Int32",
                "bpo": "Int32",
                "balls": "Int32",
                "economy": float,
                "start_date": "datetime64[ns]",
            }
        elif activity == "team":
            data_types = {
                "runs": "Int32",
                "bpo": "Int32",
                "rpo": float,
                "lead": "Int32",
                "innings": "Int32",
                "start_date": "datetime64[ns]",
            }

        for f in format_lookup.keys():
            print(f"Starting format {f}")
            print(f"starting {activity}")
            columns = headings[get_idx[activity]]

            if os.path.exists(f"data/{f}_{activity}.pkl"):
                df = normalise(
                    pd.read_pickle(f"data/{f}_{activity}.pkl"), activity, data_types
                )
                # Re-scrape the last couple of pages, which may have been
                # partial. Rows we already have are skipped by key, so overlap
                # is harmless even if Cricinfo's ordering has shifted.
                page_num = max(1, (len(df) // 200) - 1)
            else:
                df = pd.DataFrame(columns=columns).astype(data_types)
                page_num = 1

            seen = set(
                df[key_columns[activity]].astype(str).itertuples(index=False, name=None)
            )
            new_rows = []
            more_results = True
            while more_results:
                print(f"Scraping page {page_num}")

                try:
                    html = getpage(page_num, f, activity)

                    more_results, rows, page_size, skip_cache = parse_page(
                        html, activity, f
                    )
                    added = 0
                    for row in rows:
                        key = row_key(row, activity, columns)
                        if key not in seen:
                            seen.add(key)
                            new_rows.append(row)
                            added += 1
                    print(f"{added} new rows ({len(rows)} on page)")

                    # Always remove the last page visited as it may not be complete.
                    if cache_dir is not None and os.path.exists(
                        cache_path(page_num, f, activity)
                    ):
                        if not more_results or page_size < 200 or skip_cache:
                            os.remove(cache_path(page_num, f, activity))

                    page_num += 1
                except TypeError as e:
                    remove_path = cache_path(page_num, f, activity)
                    if cache_dir is not None and os.path.exists(remove_path):
                        print(f"Bad cache entry found, removing: {remove_path}")
                        print()
                        os.remove(remove_path)
                    raise e
                except KeyError as e:
                    print(
                        f"Unknown team code: {e} (update teams.py). Saving and skipping"
                    )
                    print()

                    more_results = False

            if new_rows:
                df = pd.concat(
                    [
                        df,
                        pd.DataFrame(columns=columns, data=new_rows).astype(data_types),
                    ],
                    ignore_index=True,
                )
            df = normalise(df, activity, data_types)
            df.to_pickle(f"data/{f}_{activity}.pkl")
            df.to_csv(f"data/{f}_{activity}.csv")
    print("All done!")


def cache_path(page_num, f, activity):
    return f"{cache_dir}/{f}-{activity}-{page_num}.html"


def getpage(page_num, f, activity):
    from_cache = False
    format_id = format_lookup[f]
    url = f"https://stats.espncricinfo.com/ci/engine/stats/index.html?class={format_id};filter=advanced;orderby=start;page={page_num};size=200;template=results;type={activity};view=innings"

    print(url)

    if cache_dir is not None and os.path.exists(cache_path(page_num, f, activity)):
        print(f"From cache: {cache_path(page_num, f, activity)}")
        with open(cache_path(page_num, f, activity)) as c:
            webpage = c.read()
            from_cache = True
    else:
        # put a sleep in there so we don't hammer the cricinfo site too much
        time.sleep(15)
        # fetch_body only returns valid results pages, so we never cache an
        # error page.
        webpage = fetch_body(url)

    if cache_dir is not None and not from_cache:
        with open(cache_path(page_num, f, activity), "w") as c:
            c.write(webpage)

    html = HTMLParser(webpage)
    return html


class FetchError(Exception):
    pass


# apify/cheerio-scraper
APIFY_ACTOR = "YrQuEkowkNCLdk4j2"


APIFY_API = "https://api.apify.com/v2"
# How long a single Apify run may take. The UNBLOCKER proxy can be slow, and
# the run-sync endpoints give up after 300 seconds, so we start the run
# asynchronously and poll it instead.
APIFY_RUN_TIMEOUT = 900


def apify_request(method, path, **kwargs):
    params = {"token": apify_token, **kwargs.pop("params", {})}
    resp = requests.request(
        method, f"{APIFY_API}{path}", params=params, timeout=90, **kwargs
    )
    resp.raise_for_status()
    return resp.json()


def fetch_via_apify(url):
    run_input = {
        "startUrls": [{"url": url}],
        "pageFunction": "async function pageFunction(context) { return { body: context.body }; }",
        # Cricinfo blocks the default datacenter proxies with a 403.
        "proxyConfiguration": {
            "useApifyProxy": True,
            "apifyProxyGroups": ["UNBLOCKER"],
        },
        "ignoreSslErrors": True,
        # The UNBLOCKER proxy can take longer than the default
        # 60 seconds to return a page, so give each request more time. Three
        # attempts at 180 seconds each fit inside APIFY_RUN_TIMEOUT.
        "pageLoadTimeoutSecs": 180,
        "maxRequestRetries": 2,
    }
    run = apify_request(
        "POST",
        f"/acts/{APIFY_ACTOR}/runs",
        params={"timeout": APIFY_RUN_TIMEOUT, "waitForFinish": 60},
        json=run_input,
    )["data"]

    # waitForFinish returns early (after at most 60 seconds) if the run is
    # still going, so keep polling until it reaches a terminal state.
    while run["status"] in ("READY", "RUNNING", "TIMING-OUT", "ABORTING"):
        run = apify_request(
            "GET", f"/actor-runs/{run['id']}", params={"waitForFinish": 60}
        )["data"]

    if run["status"] != "SUCCEEDED":
        raise FetchError(f"Apify run {run['id']} finished with status {run['status']}")

    items = apify_request(
        "GET",
        f"/datasets/{run['defaultDatasetId']}/items",
        params={"clean": "true", "format": "json"},
    )
    if not items or not items[0].get("body"):
        raise FetchError("Apify returned no page body (request was probably blocked)")
    return items[0]["body"]


firefox_driver = None


def get_firefox():
    global firefox_driver
    if firefox_driver is None:
        try:
            from selenium import webdriver
        except ImportError:
            raise SystemExit(
                "USE_FIREFOX is set but selenium is not installed: "
                "pip install selenium"
            )
        # Selenium finds the installed Firefox and downloads a matching
        # geckodriver itself.
        firefox_driver = webdriver.Firefox()
        firefox_driver.set_page_load_timeout(120)
        atexit.register(firefox_driver.quit)
    return firefox_driver


def load_in_firefox(driver, url, wait):
    from selenium.common.exceptions import WebDriverException

    try:
        driver.get(url)
    except WebDriverException as e:
        raise FetchError(f"Firefox failed to load the page: {e.msg}")
    # get() returns once the page has loaded, but give it a little longer in
    # case the results arrive after a redirect.
    deadline = time.time() + wait
    body = driver.page_source
    while not is_results_page(body) and time.time() < deadline:
        time.sleep(2)
        body = driver.page_source
    return body


def fetch_via_firefox(url, wait=30):
    driver = get_firefox()
    body = load_in_firefox(driver, url, wait)

    # If Cricinfo blocks the page, hand over to the person running the
    # scrape: they can sort it out in the Firefox window, then we retry the
    # same page in the same browser session.
    while not is_results_page(body) and sys.stdin.isatty():
        print()
        print(f"Firefox didn't get a results page for {url}")
        answer = input(
            "Fix it in the Firefox window, then press Enter to retry "
            "(or type 'skip' to use the normal retries): "
        )
        if answer.strip().lower() == "skip":
            break
        body = load_in_firefox(driver, url, wait)
    return body


def is_results_page(body):
    # Every stats results page, including an empty one, has this caption.
    # Anything else is a block page, maintenance page, etc.
    return "Innings by innings list" in body


def fetch_body(url, max_retries=5):
    for attempt in range(max_retries):
        try:
            if use_firefox:
                body = fetch_via_firefox(url)
            elif apify_token:
                body = fetch_via_apify(url)
            else:
                resp = requests.get(url, timeout=30)
                resp.raise_for_status()
                body = resp.text

            if is_results_page(body):
                return body
            print(f"Unexpected page content: {body.strip()[:200]!r}")
        except (requests.exceptions.RequestException, FetchError) as e:
            print(f"This error occurred: {e}")
            if getattr(e, "response", None) is not None:
                print(f"Status: {e.response.status_code}")
                print(f"Body: {e.response.text[:500]}")

        if attempt < max_retries - 1:
            delay = 5 * (attempt + 1)
            print(f"Retrying in {delay} seconds...")
            time.sleep(delay)

    raise FetchError(f"Failed to fetch {url} after {max_retries} attempts")


if cache_dir is not None and not os.path.exists(cache_dir):
    os.makedirs(cache_dir)

scrape_pages()
