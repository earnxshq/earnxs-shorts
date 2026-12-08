#!/usr/bin/env python3
"""EarnXS weekly YouTube report.

Reads YT_TOKEN_JSON, pulls YouTube Analytics for the last 28 days and the 28 days
before, compares with the growth targets, posts the report as a GitHub issue and
closes last week's report issue. Runs free on GitHub Actions (no Claude needed).
"""
import datetime as dt
import json
import os
import sys
import urllib.parse

import requests

ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"
DATA = "https://www.googleapis.com/youtube/v3"
SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
RECONNECT_MSG = ("Reconnect YouTube with YouTube Analytics (read-only) permission "
                 "and update YT_TOKEN_JSON")
TITLE_PREFIX = "EarnXS weekly report"
LAG_DAYS = 2          # YouTube Analytics data is usually 1-2 days behind
STUDIO = "check in Studio"


class NeedReconnect(Exception):
    pass


# ---------- auth ----------
def access_token():
    raw = os.environ.get("YT_TOKEN_JSON", "").strip()
    if not raw:
        sys.exit("YT_TOKEN_JSON secret is missing. " + RECONNECT_MSG)
    tok = json.loads(raw)
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": tok["client_id"], "client_secret": tok["client_secret"],
        "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"}, timeout=30)
    if r.status_code != 200:
        sys.exit(f"Could not refresh the YouTube login ({r.status_code}: {r.text[:200]}). " + RECONNECT_MSG)
    at = r.json()["access_token"]
    info = requests.get("https://oauth2.googleapis.com/tokeninfo",
                        params={"access_token": at}, timeout=30)
    scopes = info.json().get("scope", "").split() if info.ok else []
    if scopes and SCOPE not in scopes and SCOPE.replace(".readonly", "-monetary.readonly") not in scopes:
        raise NeedReconnect(f"The YouTube login has these permissions only: {', '.join(scopes)}")
    return at


# ---------- API helpers ----------
def report(at, start, end, metrics, dimensions=None, filters=None, sort=None, max_results=None):
    p = {"ids": "channel==MINE", "startDate": start, "endDate": end, "metrics": metrics}
    if dimensions: p["dimensions"] = dimensions
    if filters: p["filters"] = filters
    if sort: p["sort"] = sort
    if max_results: p["maxResults"] = max_results
    r = requests.get(ANALYTICS, params=p, headers={"Authorization": f"Bearer {at}"}, timeout=60)
    if r.status_code in (401, 403):
        body = r.text
        if "insufficient" in body.lower() or "scope" in body.lower() or r.status_code == 401:
            raise NeedReconnect(body[:300])
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code} {r.text[:300]}")
    d = r.json()
    cols = [h["name"] for h in d.get("columnHeaders", [])]
    return [dict(zip(cols, row)) for row in d.get("rows", []) or []]


def try_report(*a, **k):
    try:
        return report(*a, **k), None
    except NeedReconnect:
        raise
    except Exception as e:  # metric/dimension not supported
        return None, str(e)


BASE = "views,estimatedMinutesWatched,averageViewDuration,subscribersGained,subscribersLost"


def period(at, start, end):
    out = {"start": start, "end": end}
    tot, _ = try_report(at, start, end, BASE + ",engagedViews")
    out["engaged_ok"] = tot is not None
    if tot is None:
        tot, err = try_report(at, start, end, BASE)
        if tot is None:
            raise RuntimeError("Channel totals failed: " + err)
    out["total"] = tot[0] if tot else {}
    # split by content type
    split = None
    for metrics in (BASE + ",engagedViews", BASE,
                    "views,estimatedMinutesWatched,averageViewDuration"):
        split, _ = try_report(at, start, end, metrics, dimensions="creatorContentType")
        if split is not None:
            break
    out["by_type"] = {r["creatorContentType"]: r for r in (split or [])}
    out["split_ok"] = split is not None
    out["subs_by_type"] = split is not None and any("subscribersGained" in r for r in split or [])
    return out


def iso_seconds(d):
    # PT1M5S -> 65
    import re
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 0
    dd, h, mi, s = (int(x or 0) for x in m.groups())
    return dd * 86400 + h * 3600 + mi * 60 + s


def video_info(at, ids):
    info = {}
    for i in range(0, len(ids), 50):
        r = requests.get(f"{DATA}/videos", params={"part": "snippet,contentDetails",
                         "id": ",".join(ids[i:i + 50])},
                         headers={"Authorization": f"Bearer {at}"}, timeout=60)
        if r.ok:
            for it in r.json().get("items", []):
                info[it["id"]] = (it["snippet"]["title"], iso_seconds(it["contentDetails"]["duration"]))
    return info


def top_videos(at, start, end):
    """Top 5 long-form and top 5 Shorts by views."""
    res = {}
    for key, ctype in (("long", "VIDEO_ON_DEMAND"), ("shorts", "SHORTS")):
        rows, _ = try_report(at, start, end, "views,averageViewDuration", dimensions="video",
                             filters=f"creatorContentType=={ctype}", sort="-views", max_results=5)
        res[key] = rows
    if res["long"] is None or res["shorts"] is None:
        # fallback: top 50 overall, Shorts = 3 minutes or less
        rows = report(at, start, end, "views,averageViewDuration", dimensions="video",
                      sort="-views", max_results=50)
        info = video_info(at, [r["video"] for r in rows])
        res = {"long": [r for r in rows if info.get(r["video"], ("", 999))[1] > 180][:5],
               "shorts": [r for r in rows if info.get(r["video"], ("", 999))[1] <= 180][:5]}
    ids = [r["video"] for k in res for r in res[k]]
    info = video_info(at, ids) if ids else {}
    for k in res:
        for r in res[k]:
            r["title"] = info.get(r["video"], (r["video"], 0))[0]
    return res


# ---------- formatting ----------
def mmss(sec):
    sec = int(round(sec or 0))
    return f"{sec // 60}:{sec % 60:02d}"


def num(x, dec=0):
    if x is None:
        return "–"
    return f"{x:,.{dec}f}"


def change(cur, prev):
    if cur is None or prev in (None, 0):
        return "–"
    pct = (cur - prev) / prev * 100
    return f"{'+' if pct >= 0 else ''}{pct:.0f}%"


def target_status(val, t30, t90):
    if val is None:
        return STUDIO
    if val >= t90:
        return "✅ day-90 target met"
    if val >= t30:
        return "✅ day-30 target met"
    return f"⬜ below day-30 target ({val / t30 * 100:.0f}% of it)"


def g(d, k):
    v = d.get(k)
    return float(v) if v is not None else None


def build(cur, prev, top, today):
    L = []
    L.append(f"Period: **{cur['start']} to {cur['end']}** (last 28 days), compared with "
             f"{prev['start']} to {prev['end']}. YouTube Analytics data runs about {LAG_DAYS} days behind.\n")

    # --- channel totals
    L.append("## Channel totals (28 days)\n")
    L.append("| Metric | Last 28 days | Previous 28 days | Change |")
    L.append("|---|---:|---:|---:|")
    ct, pt = cur["total"], prev["total"]
    rows = [("Views", "views", num), ("Watch hours", "estimatedMinutesWatched", None),
            ("Average view duration", "averageViewDuration", None),
            ("Subscribers gained", "subscribersGained", num), ("Subscribers lost", "subscribersLost", num)]
    if cur["engaged_ok"]:
        rows.insert(1, ("Engaged views", "engagedViews", num))
    for label, k, f in rows:
        a, b = g(ct, k), g(pt, k)
        if k == "estimatedMinutesWatched":
            sa, sb = num(a / 60 if a is not None else None, 1), num(b / 60 if b is not None else None, 1)
            a, b = (a or 0) / 60, (b or 0) / 60
        elif k == "averageViewDuration":
            sa, sb = mmss(a), mmss(b)
        else:
            sa, sb = f(a), f(b)
        L.append(f"| {label} | {sa} | {sb} | {change(a, b)} |")
    net_c = (g(ct, "subscribersGained") or 0) - (g(ct, "subscribersLost") or 0)
    net_p = (g(pt, "subscribersGained") or 0) - (g(pt, "subscribersLost") or 0)
    L.append(f"| **Net subscribers** | **{net_c:+,.0f}** | {net_p:+,.0f} | |\n")

    # --- split
    L.append("## Long-form vs Shorts\n")
    if not cur["split_ok"]:
        L.append(f"The API did not return the long-form / Shorts split: {STUDIO}.\n")
    else:
        L.append("| | Long-form now | Long-form before | Shorts now | Shorts before |")
        L.append("|---|---:|---:|---:|---:|")
        lc, lp = cur["by_type"].get("VIDEO_ON_DEMAND", {}), prev["by_type"].get("VIDEO_ON_DEMAND", {})
        sc, sp = cur["by_type"].get("SHORTS", {}), prev["by_type"].get("SHORTS", {})
        def cell(d, k):
            v = g(d, k)
            if v is None:
                return "–"
            if k == "estimatedMinutesWatched":
                return num(v / 60, 1)
            if k == "averageViewDuration":
                return mmss(v)
            return num(v)
        labels = [("Views", "views"), ("Engaged views", "engagedViews"),
                  ("Watch hours", "estimatedMinutesWatched"), ("Avg view duration", "averageViewDuration"),
                  ("Subscribers gained", "subscribersGained")]
        for label, k in labels:
            if any(k in d for d in (lc, sc, lp, sp)):
                L.append(f"| {label} | {cell(lc, k)} | {cell(lp, k)} | {cell(sc, k)} | {cell(sp, k)} |")
        L.append("")

    # --- targets
    L.append("## Targets (day 30 / day 90)\n")
    L.append("| Target | Now | Day 30 | Day 90 | Status |")
    L.append("|---|---:|---:|---:|---|")
    lc = cur["by_type"].get("VIDEO_ON_DEMAND", {}) if cur["split_ok"] else {}
    sc = cur["by_type"].get("SHORTS", {}) if cur["split_ok"] else {}
    # Shorts stayed-to-watch: not in the API
    L.append(f"| Shorts stayed to watch | {STUDIO} | 40% | 50% | {STUDIO} (Shorts > Audience retention > Stayed to watch) |")
    avd = g(lc, "averageViewDuration")
    L.append(f"| Long-form avg view duration | {mmss(avd) if avd is not None else STUDIO} | 2:45 | 3:30 | "
             f"{target_status(avd, 165, 210)} |")
    wm = g(lc, "estimatedMinutesWatched")
    wh = wm / 60 if wm is not None else None
    L.append(f"| Long-form watch hours (28 days) | {num(wh, 1) if wh is not None else STUDIO} | 20 | 60 | "
             f"{target_status(wh, 20, 60)} |")
    L.append(f"| Returning viewers (28 days) | {STUDIO} | 100 | 300 | {STUDIO} (Audience tab) |")
    sv = g(sc, "views")
    if cur["subs_by_type"] and sv:
        ratio = (g(sc, "subscribersGained") or 0) / sv * 1000
        L.append(f"| Subscribers per 1,000 Shorts views | {ratio:.1f} | 3 | 5 | {target_status(ratio, 3, 5)} |")
    elif sv:
        ratio = (g(ct, "subscribersGained") or 0) / sv * 1000
        L.append(f"| Subscribers per 1,000 Shorts views | {STUDIO} (all subscribers ÷ Shorts views ≈ {ratio:.1f}) | 3 | 5 | {STUDIO} |")
    else:
        L.append(f"| Subscribers per 1,000 Shorts views | {STUDIO} | 3 | 5 | {STUDIO} |")
    L.append("")

    # --- top lists
    for key, label in (("long", "Top 5 long-form videos"), ("shorts", "Top 5 Shorts")):
        L.append(f"## {label} (by views, last 28 days)\n")
        rows = top.get(key) or []
        if not rows:
            L.append("No views in this period.\n")
            continue
        L.append("| # | Title | Views | Avg view duration |")
        L.append("|---:|---|---:|---:|")
        for i, r in enumerate(rows, 1):
            t = r["title"].replace("|", "/")
            L.append(f"| {i} | [{t}](https://youtu.be/{r['video']}) | {num(float(r['views']))} | "
                     f"{mmss(float(r.get('averageViewDuration') or 0))} |")
        L.append("")
    L.append(f"_Made automatically on {today} by the weekly-report workflow (free, runs on GitHub)._")
    return "\n".join(L)


# ---------- GitHub issue ----------
def gh(method, path, **kw):
    r = requests.request(method, f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}{path}",
                         headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                                  "Accept": "application/vnd.github+json"}, timeout=30, **kw)
    r.raise_for_status()
    return r.json() if r.text else {}


def post_issue(title, body):
    old = [i for i in gh("GET", "/issues?state=open&per_page=100")
           if i["title"].startswith(TITLE_PREFIX) and "pull_request" not in i]
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    new = gh("POST", "/issues", json={"title": title, "body": body + (f"\n\ncc @{owner}" if owner else "")})
    for i in old:
        gh("POST", f"/issues/{i['number']}/comments", json={"body": f"Replaced by #{new['number']}."})
        gh("PATCH", f"/issues/{i['number']}", json={"state": "closed", "state_reason": "completed"})
    print(f"Created issue #{new['number']}: {new['html_url']}  (closed {len(old)} older report(s))")
    return new


def main():
    today = dt.datetime.utcnow().date()
    end = today - dt.timedelta(days=LAG_DAYS)
    start = end - dt.timedelta(days=27)
    pend = start - dt.timedelta(days=1)
    pstart = pend - dt.timedelta(days=27)
    try:
        at = access_token()
        cur = period(at, start.isoformat(), end.isoformat())
        prev = period(at, pstart.isoformat(), pend.isoformat())
        top = top_videos(at, start.isoformat(), end.isoformat())
    except NeedReconnect as e:
        print(f"::error::{RECONNECT_MSG}")
        print(RECONNECT_MSG + "\nDetails: " + str(e))
        sys.exit(1)
    body = build(cur, prev, top, today.isoformat())
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        open(summary, "a").write(body + "\n")
    if "--dry" in sys.argv or not os.environ.get("GITHUB_TOKEN"):
        print(body)
        return
    post_issue(f"{TITLE_PREFIX} – {today.strftime('%-d %b %Y')}", body)


if __name__ == "__main__":
    main()
