#!/usr/bin/env python3
"""Generate profile stats cards from GitHub, including private contributions."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

API = "https://api.github.com"
GRAPHQL = "https://api.github.com/graphql"
USERNAME = os.environ.get("STATS_USERNAME", "sudeepgtm777")

THEME = {
    "bg": "#1a1b27",
    "title": "#70a5fd",
    "text": "#38bdae",
    "icon": "#bf91f3",
    "muted": "#a9b1d6",
    "ring": "#70a5fd",
    "fire": "#fb923c",
}

LANG_FALLBACK = "#8b9bb4"


class GitHubError(RuntimeError):
    pass


def token() -> str | None:
    return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or os.environ.get("STATS_TOKEN")


def gh_api(path: str, payload: dict | None = None) -> dict | list:
    command = ["gh", "api", path]
    if payload is not None:
        command.extend(["--method", "POST", "--input", "-"])
    try:
        completed = subprocess.run(
            command,
            input=None if payload is None else json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitHubError("GitHub CLI is required when GH_TOKEN is not set.") from exc
    if completed.returncode != 0:
        raise GitHubError(completed.stderr.strip() or f"gh api failed for {path}")
    return json.loads(completed.stdout) if completed.stdout else {}


def request(url: str, payload: dict | None = None, extra_headers: dict | None = None) -> dict | list:
    auth = token()
    if not auth:
        path = url.removeprefix(API).removeprefix("/")
        if url == GRAPHQL:
            path = "graphql"
        return gh_api(path, payload)

    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {auth}",
        "User-Agent": "sudeepgtm777-stats-cards",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if extra_headers:
        headers.update(extra_headers)
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="GET" if payload is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise GitHubError(f"{exc.code} {url}: {detail}") from exc


def graphql(query: str, variables: dict | None = None) -> dict:
    result = request(GRAPHQL, {"query": query, "variables": variables or {}})
    if result.get("errors"):
        raise GitHubError(f"GraphQL error: {result['errors']}")
    return result["data"]


def paginate_graphql(query: str, path: list[str], variables: dict | None = None) -> list[dict]:
    nodes: list[dict] = []
    cursor = None
    while True:
        vars_ = dict(variables or {})
        vars_["cursor"] = cursor
        data = graphql(query, vars_)
        current = data
        for key in path:
            current = current[key]
        nodes.extend(current["nodes"])
        page = current["pageInfo"]
        if not page["hasNextPage"]:
            return nodes
        cursor = page["endCursor"]


def format_count(value: int) -> str:
    if value >= 1000:
        text = f"{value / 1000:.1f}".rstrip("0").rstrip(".")
        return f"{text}k"
    return str(value)


def format_day(value: date, with_year: bool = True) -> str:
    if with_year:
        return f"{value.strftime('%b')} {value.day}, {value.year}"
    return f"{value.strftime('%b')} {value.day}"


def format_range(start: date | None, end: date | None) -> str:
    if not start or not end:
        return "No current streak"
    if start == end:
        return format_day(start)
    if start.year == end.year:
        return f"{format_day(start, with_year=False)} - {format_day(end)}"
    return f"{format_day(start)} - {format_day(end)}"


def year_windows(start: date, end: date) -> list[tuple[date, date]]:
    windows = []
    cursor = start
    while cursor <= end:
        window_end = min(cursor + timedelta(days=364), end)
        windows.append((cursor, window_end))
        cursor = window_end + timedelta(days=1)
    return windows


def load_profile() -> dict:
    data = graphql(
        """
        query {
          viewer {
            login
            name
            createdAt
            pullRequests { totalCount }
            issues { totalCount }
          }
        }
        """
    )
    viewer = data["viewer"]
    if viewer["login"].lower() != USERNAME.lower():
        raise GitHubError(f"Token belongs to {viewer['login']}, expected {USERNAME}.")
    return viewer


def load_contribution_days(created_at: str) -> list[tuple[date, int]]:
    start = datetime.fromisoformat(created_at.replace("Z", "+00:00")).date()
    today = datetime.now(timezone.utc).date()
    days: dict[date, int] = {}
    query = """
    query($from: DateTime!, $to: DateTime!) {
      viewer {
        contributionsCollection(from: $from, to: $to) {
          contributionCalendar {
            weeks {
              contributionDays {
                date
                contributionCount
              }
            }
          }
        }
      }
    }
    """
    for window_start, window_end in year_windows(start, today):
        data = graphql(
            query,
            {
                "from": f"{window_start.isoformat()}T00:00:00Z",
                "to": f"{window_end.isoformat()}T23:59:59Z",
            },
        )
        weeks = data["viewer"]["contributionsCollection"]["contributionCalendar"]["weeks"]
        for week in weeks:
            for day in week["contributionDays"]:
                day_date = date.fromisoformat(day["date"])
                if window_start <= day_date <= window_end:
                    days[day_date] = day["contributionCount"]
    return sorted(days.items())


def streaks(days: list[tuple[date, int]]) -> dict:
    today = datetime.now(timezone.utc).date()
    counts = dict(days)
    total = sum(counts.values())

    longest = 0
    longest_start = None
    longest_end = None
    run = 0
    run_start = None
    previous = None
    for day, count in days:
        consecutive = previous is not None and day == previous + timedelta(days=1)
        if count > 0:
            if run > 0 and consecutive:
                run += 1
            else:
                run = 1
                run_start = day
            if run > longest:
                longest = run
                longest_start = run_start
                longest_end = day
        else:
            run = 0
            run_start = None
        previous = day

    cursor = today if counts.get(today, 0) > 0 else today - timedelta(days=1)
    current = 0
    current_end = None
    current_start = None
    while counts.get(cursor, 0) > 0:
        current += 1
        current_end = cursor if current_end is None else current_end
        current_start = cursor
        cursor -= timedelta(days=1)

    first_day = days[0][0] if days else today
    return {
        "total": total,
        "current": current,
        "current_start": current_start,
        "current_end": current_end,
        "longest": longest,
        "longest_start": longest_start,
        "longest_end": longest_end,
        "since": first_day,
        "today": today,
    }


def load_owned_repos() -> list[dict]:
    return paginate_graphql(
        """
        query($cursor: String) {
          viewer {
            repositories(
              first: 50
              after: $cursor
              ownerAffiliations: OWNER
              isFork: false
              orderBy: { field: UPDATED_AT, direction: DESC }
            ) {
              pageInfo { hasNextPage endCursor }
              nodes {
                nameWithOwner
                stargazerCount
                languages(first: 20, orderBy: { field: SIZE, direction: DESC }) {
                  edges { size node { name color } }
                }
              }
            }
          }
        }
        """,
        ["viewer", "repositories"],
    )


def load_contributed_repos() -> list[dict]:
    return paginate_graphql(
        """
        query($cursor: String) {
          viewer {
            repositoriesContributedTo(
              first: 50
              after: $cursor
              includeUserRepositories: false
              contributionTypes: [COMMIT, PULL_REQUEST, REPOSITORY]
            ) {
              pageInfo { hasNextPage endCursor }
              nodes {
                nameWithOwner
                languages(first: 20, orderBy: { field: SIZE, direction: DESC }) {
                  edges { size node { name color } }
                }
              }
            }
          }
        }
        """,
        ["viewer", "repositoriesContributedTo"],
    )


def language_totals(repos: list[dict]) -> list[dict]:
    sizes: dict[str, int] = defaultdict(int)
    colors: dict[str, str] = {}
    seen = set()
    for repo in repos:
        name = repo["nameWithOwner"]
        if name in seen:
            continue
        seen.add(name)
        for edge in repo.get("languages", {}).get("edges") or []:
            lang = edge["node"]["name"]
            sizes[lang] += edge["size"]
            if edge["node"].get("color"):
                colors[lang] = edge["node"]["color"]
    total = sum(sizes.values()) or 1
    ranked = sorted(sizes.items(), key=lambda item: item[1], reverse=True)[:8]
    return [
        {
            "name": name,
            "size": size,
            "percent": size * 100 / total,
            "color": colors.get(name, LANG_FALLBACK),
        }
        for name, size in ranked
    ]


def total_commits() -> int:
    query = urllib.parse.urlencode({"q": f"author:{USERNAME}", "per_page": 1})
    result = request(f"{API}/search/commits?{query}")
    if not isinstance(result, dict) or "total_count" not in result:
        raise GitHubError(f"Could not read commit count: {result}")
    return int(result["total_count"])


def star_icon() -> str:
    return (
        '<svg class="icon" viewBox="0 0 16 16" width="16" height="16">'
        '<path fill-rule="evenodd" d="M8 .25a.75.75 0 01.673.418l1.882 3.815 4.21.612a.75.75 0 01.416 1.279l-3.046 2.97.719 4.192a.75.75 0 01-1.088.791L8 12.347l-3.766 1.98a.75.75 0 01-1.088-.79l.72-4.194L.818 6.374a.75.75 0 01.416-1.28l4.21-.611L7.327.668A.75.75 0 018 .25zm0 2.445L6.615 5.5a.75.75 0 01-.564.41l-3.097.45 2.24 2.184a.75.75 0 01.216.664l-.528 3.084 2.769-1.456a.75.75 0 01.698 0l2.77 1.456-.53-3.084a.75.75 0 01.216-.664l2.24-2.183-3.096-.45a.75.75 0 01-.564-.41L8 2.694v.001z"/>'
        "</svg>"
    )


def commit_icon() -> str:
    return (
        '<svg class="icon" viewBox="0 0 16 16" width="16" height="16">'
        '<path fill-rule="evenodd" d="M10.5 7.75a2.5 2.5 0 11-5 0 2.5 2.5 0 015 0zm1.43.75a4.002 4.002 0 01-7.86 0H.75a.75.75 0 110-1.5h3.32a4.002 4.002 0 017.86 0h3.32a.75.75 0 110 1.5h-3.32z"/>'
        "</svg>"
    )


def pr_icon() -> str:
    return (
        '<svg class="icon" viewBox="0 0 16 16" width="16" height="16">'
        '<path fill-rule="evenodd" d="M7.177 3.073L9.573.677A.25.25 0 0110 .854v4.792a.25.25 0 01-.427.177L7.177 3.427a.25.25 0 010-.354zM3.75 2.5a.75.75 0 100 1.5.75.75 0 000-1.5zm-2.25.75a2.25 2.25 0 113 2.122v5.256a2.251 2.251 0 11-1.5 0V5.372A2.25 2.25 0 011.5 3.25zM11 2.5h-1V4h1a1 1 0 011 1v5.628a2.251 2.251 0 101.5 0V5A2.5 2.5 0 0011 2.5zm1 10.25a.75.75 0 111.5 0 .75.75 0 01-1.5 0zM3.75 12a.75.75 0 100 1.5.75.75 0 000-1.5z"/>'
        "</svg>"
    )


def issue_icon() -> str:
    return (
        '<svg class="icon" viewBox="0 0 16 16" width="16" height="16">'
        '<path fill-rule="evenodd" d="M8 1.5a6.5 6.5 0 100 13 6.5 6.5 0 000-13zM0 8a8 8 0 1116 0A8 8 0 010 8zm9 3a1 1 0 11-2 0 1 1 0 012 0zm-.25-6.25a.75.75 0 00-1.5 0v3.5a.75.75 0 001.5 0v-3.5z"/>'
        "</svg>"
    )


def render_stats(name: str, stars: int, commits: int, prs: int, issues: int) -> str:
    rows = [
        (star_icon(), "Total Stars Earned:", format_count(stars)),
        (commit_icon(), "Total Commits:", format_count(commits)),
        (pr_icon(), "Total PRs:", format_count(prs)),
        (issue_icon(), "Total Issues:", format_count(issues)),
    ]
    body = []
    for index, (icon, label, value) in enumerate(rows):
        y = index * 25
        delay = 450 + index * 150
        body.append(
            f'''
      <g class="stagger" style="animation-delay: {delay}ms" transform="translate(25, {y})">
        {icon}
        <text class="stat bold" x="25" y="12.5">{escape(label)}</text>
        <text class="stat bold" x="200" y="12.5">{escape(value)}</text>
      </g>'''
        )
    title = f"{name}'s GitHub Stats" if name else "GitHub Stats"
    return f'''<svg width="345" height="170" viewBox="0 0 345 170" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{escape(title)}">
  <style>
    .header {{ font: 600 18px 'Segoe UI', Ubuntu, Sans-Serif; fill: {THEME["title"]}; }}
    .stat {{ font: 600 14px 'Segoe UI', Ubuntu, Sans-Serif; fill: {THEME["text"]}; }}
    .bold {{ font-weight: 700; }}
    .icon {{ fill: {THEME["icon"]}; }}
    .stagger {{ opacity: 1; }}
  </style>
  <rect x="0.5" y="0.5" rx="12" width="344" height="169" fill="{THEME["bg"]}" />
  <text class="header" x="25" y="35">{escape(title)}</text>
  <g transform="translate(0, 55)">
    {''.join(body)}
  </g>
</svg>
'''


def render_langs(languages: list[dict]) -> str:
    bar = []
    offset = 0.0
    for lang in languages:
        width = 250 * lang["percent"] / 100
        bar.append(
            f'<rect x="{offset:.2f}" y="0" width="{width:.2f}" height="8" fill="{escape(lang["color"])}" />'
        )
        offset += width

    labels = []
    for index, lang in enumerate(languages):
        col = 0 if index < 4 else 150
        row = (index % 4) * 25
        delay = 450 + (index % 4) * 150
        labels.append(
            f'''
      <g transform="translate({col}, {row})">
        <g class="stagger" style="animation-delay: {delay}ms">
          <circle cx="5" cy="6" r="5" fill="{escape(lang["color"])}" />
          <text class="lang-name" x="15" y="10">{escape(lang["name"])} {lang["percent"]:.2f}%</text>
        </g>
      </g>'''
        )

    return f'''<svg width="300" height="190" viewBox="0 0 300 190" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Most Used Languages">
  <style>
    .header {{ font: 600 18px 'Segoe UI', Ubuntu, Sans-Serif; fill: {THEME["title"]}; }}
    .lang-name {{ font: 400 11px 'Segoe UI', Ubuntu, Sans-Serif; fill: {THEME["text"]}; }}
    .stagger {{ opacity: 1; }}
  </style>
  <rect x="0.5" y="0.5" rx="12" width="299" height="189" fill="{THEME["bg"]}" />
  <text class="header" x="25" y="35">Most Used Languages</text>
  <g transform="translate(25, 55)">
    <clipPath id="lang-bar"><rect x="0" y="0" width="250" height="8" rx="5" /></clipPath>
    <g clip-path="url(#lang-bar)">
      <rect x="0" y="0" width="250" height="8" fill="#2a2e3f" />
      {''.join(bar)}
    </g>
    <g transform="translate(0, 25)">
      {''.join(labels)}
    </g>
  </g>
</svg>
'''


def render_streak(stats: dict) -> str:
    current_range = format_range(stats["current_start"], stats["current_end"])
    longest_range = format_range(stats["longest_start"], stats["longest_end"])
    since = f"{format_day(stats['since'])} - Present"
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 830 195" width="830" height="195" role="img" aria-label="GitHub contribution streak">
  <style>
    .big {{ font: 700 28px 'Segoe UI', Ubuntu, Sans-Serif; fill: {THEME["title"]}; }}
    .label {{ font: 400 14px 'Segoe UI', Ubuntu, Sans-Serif; fill: {THEME["title"]}; }}
    .date {{ font: 400 12px 'Segoe UI', Ubuntu, Sans-Serif; fill: {THEME["muted"]}; }}
    .fire {{ fill: {THEME["fire"]}; }}
    .ring {{ fill: none; stroke: {THEME["ring"]}; stroke-width: 6; }}
  </style>
  <rect x="0.5" y="0.5" width="829" height="194" rx="12" fill="{THEME["bg"]}" />
  <line x1="276.67" y1="28" x2="276.67" y2="170" stroke="#e4e2e2" stroke-opacity="0.25" />
  <line x1="553.33" y1="28" x2="553.33" y2="170" stroke="#e4e2e2" stroke-opacity="0.25" />

  <text class="big" x="138.33" y="80" text-anchor="middle">{stats["total"]:,}</text>
  <text class="label" x="138.33" y="116" text-anchor="middle">Total Contributions</text>
  <text class="date" x="138.33" y="148" text-anchor="middle">{escape(since)}</text>

  <circle class="ring" cx="415" cy="86" r="36" />
  <path class="fire" d="M415 34c3 6 2 9-1 12 6-1 10 3 10 9 0 7-6 13-13 13s-13-6-13-13c0-6 4-10 8-14 1 4 3 6 5 6 2-4 2-8 4-13z" />
  <text class="big" x="415" y="96" text-anchor="middle">{stats["current"]}</text>
  <text class="label" x="415" y="142" text-anchor="middle">Current Streak</text>
  <text class="date" x="415" y="164" text-anchor="middle">{escape(current_range)}</text>

  <text class="big" x="691.67" y="80" text-anchor="middle">{stats["longest"]}</text>
  <text class="label" x="691.67" y="116" text-anchor="middle">Longest Streak</text>
  <text class="date" x="691.67" y="148" text-anchor="middle">{escape(longest_range)}</text>
</svg>
'''


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=".", help="Directory for generated SVG cards")
    args = parser.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    profile = load_profile()
    days = load_contribution_days(profile["createdAt"])
    streak = streaks(days)
    owned = load_owned_repos()
    contributed = load_contributed_repos()
    languages = language_totals(owned + contributed)
    stars = sum(repo["stargazerCount"] for repo in owned)
    commits = total_commits()
    prs = profile["pullRequests"]["totalCount"]
    issues = profile["issues"]["totalCount"]
    name = profile.get("name") or profile["login"]

    cards = {
        "github-stats.svg": render_stats(name, stars, commits, prs, issues),
        "github-langs.svg": render_langs(languages),
        "github-streak.svg": render_streak(streak),
    }
    for filename, content in cards.items():
        path = out_dir / filename
        path.write_text(content, encoding="utf-8")
        if "<svg" not in content:
            raise GitHubError(f"Failed to generate {filename}")

    summary = {
        "stars": stars,
        "commits": commits,
        "prs": prs,
        "issues": issues,
        "contributions": streak["total"],
        "current_streak": streak["current"],
        "longest_streak": streak["longest"],
        "languages": [f"{lang['name']} {lang['percent']:.2f}%" for lang in languages],
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except GitHubError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1)
