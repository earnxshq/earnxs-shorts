#!/usr/bin/env python3
"""
EarnXS cloud AutoPost (runs on GitHub Actions, no Mac needed).

Every run: posts whatever is due in plan.csv to the Facebook Page, Instagram and Threads,
taking each video from this repository's public raw link. One post per platform per run.
Tokens come from GitHub Secrets only and are never written to the log.

  python3 post.py run     post anything that is due
  python3 post.py test    check that every login works, post nothing
"""
import csv
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PLAN = os.path.join(HERE, "plan.csv")
CAPS = os.path.join(HERE, "captions.json")
LOG = os.path.join(HERE, "log.txt")
STATE = os.path.join(HERE, "state.json")
TOKEN_ENC = os.path.join(HERE, "threads_token.enc")
FIELDS = ["date", "time", "platform", "short", "status", "post_id", "posted_at", "attempts", "last_try", "note"]

UTC_OFFSET = 5                      # Pakistan time
GRAPH = "https://graph.facebook.com/v25.0"
THREADS = "https://graph.threads.net/v1.0"
VIDEO_BASE = "https://raw.githubusercontent.com/earnxshq/earnxs-shorts/main"
PAGE_ID = "1524482987413928"        # EarnXS Facebook Page
IG_ID = "17841411331416198"         # @earnxshq Instagram
THREADS_ID = "29710235902000157"    # @earnxshq Threads
MAX_LATE_HOURS = 20
MIN_GAP_MIN = 45
MAX_TRIES = 3

SECRETS = [os.environ.get(k, "") for k in ("FB_PAGE_TOKEN", "THREADS_TOKEN", "STATE_KEY")]
FAILED_HARD = []


class ApiError(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(hours=UTC_OFFSET)


def clean(text):
    text = str(text)
    for s in SECRETS + [STATE_RUNTIME.get("threads_token", "")]:
        if s and len(s) > 8:
            text = text.replace(s, "***")
    return text


def log(msg):
    line = f"{now():%Y-%m-%d %H:%M}  {clean(msg)}"
    print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def http(method, url, data=None, headers=None, timeout=300):
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise ApiError(f"HTTP {e.code}: {e.read()[:400].decode('utf-8', 'replace')}")
    return json.loads(raw) if raw.strip() else {}


def get(url, params):
    return http("GET", url + "?" + urllib.parse.urlencode(params))


# ------------------------------------------------------------------ Threads token (kept alive)
STATE_RUNTIME = {}


def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE))
    return {}


def save_state(st):
    json.dump(st, open(STATE, "w"), indent=1)


def openssl(args, data):
    key = os.environ.get("STATE_KEY", "")
    if not key:
        raise ApiError("STATE_KEY secret is missing")
    p = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-a", "-A", *args, "-pass", "env:STATE_KEY"],
                       input=data, capture_output=True)
    if p.returncode != 0:
        raise ApiError("token file could not be decrypted (STATE_KEY changed?)")
    return p.stdout


def threads_token():
    if "threads_token" in STATE_RUNTIME:
        return STATE_RUNTIME["threads_token"]
    tok = ""
    if os.path.exists(TOKEN_ENC):
        try:
            tok = openssl(["-d"], open(TOKEN_ENC, "rb").read()).decode().strip()
        except ApiError as e:
            log(f"threads: {e}; using the THREADS_TOKEN secret")
    tok = tok or os.environ.get("THREADS_TOKEN", "")
    st = load_state()
    last = float(st.get("threads_refreshed", 0))
    if tok and time.time() - last > 6 * 86400:      # Threads tokens last 60 days: renew weekly
        try:
            r = get("https://graph.threads.net/refresh_access_token",
                    {"grant_type": "th_refresh_token", "access_token": tok})
            tok = r["access_token"]
            open(TOKEN_ENC, "wb").write(openssl([], tok.encode()))
            st["threads_refreshed"] = time.time()
            save_state(st)
            log("threads: login renewed for another 60 days")
        except Exception as e:
            log(f"threads: login renewal failed, will retry next run: {e}")
    STATE_RUNTIME["threads_token"] = tok
    return tok


# ------------------------------------------------------------------ posting
def video_url(stem):
    return f"{VIDEO_BASE}/{urllib.parse.quote(stem)}.mp4"


def post_facebook(stem, cap):
    tok = os.environ["FB_PAGE_TOKEN"]
    start = http("POST", f"{GRAPH}/{PAGE_ID}/video_reels", {"upload_phase": "start", "access_token": tok})
    vid = start["video_id"]
    req = urllib.request.Request(start["upload_url"], method="POST",
                                 headers={"Authorization": f"OAuth {tok}", "file_url": video_url(stem)})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            up = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise ApiError(f"Facebook upload HTTP {e.code}: {e.read()[:400].decode('utf-8', 'replace')}")
    if not up.get("success", True):
        raise ApiError(f"Facebook upload failed: {up}")
    fin = http("POST", f"{GRAPH}/{PAGE_ID}/video_reels",
               {"upload_phase": "finish", "video_id": vid, "video_state": "PUBLISHED",
                "description": cap["facebook"], "title": cap["title"], "access_token": tok})
    if not fin.get("success"):
        raise ApiError(f"Facebook publish failed: {fin}")
    for _ in range(40):
        time.sleep(15)
        s = get(f"{GRAPH}/{vid}", {"fields": "status", "access_token": tok}).get("status", {})
        if s.get("video_status") in ("ready", "published") or (s.get("publishing_phase") or {}).get("status") == "complete":
            break
        if s.get("video_status") == "error" or (s.get("processing_phase") or {}).get("status") == "error":
            raise ApiError(f"Facebook processing error: {s}")
    return vid


def post_instagram(stem, cap):
    tok = os.environ["FB_PAGE_TOKEN"]
    c = http("POST", f"{GRAPH}/{IG_ID}/media",
             {"media_type": "REELS", "video_url": video_url(stem), "caption": cap["instagram"],
              "share_to_feed": "true", "thumb_offset": "400", "access_token": tok})
    cid = c["id"]
    for _ in range(60):
        time.sleep(15)
        s = get(f"{GRAPH}/{cid}", {"fields": "status_code,status", "access_token": tok})
        if s.get("status_code") == "FINISHED":
            break
        if s.get("status_code") in ("ERROR", "EXPIRED"):
            raise ApiError(f"Instagram processing {s.get('status_code')}: {s.get('status')}")
    else:
        raise ApiError("Instagram processing took too long")
    return http("POST", f"{GRAPH}/{IG_ID}/media_publish", {"creation_id": cid, "access_token": tok})["id"]


def post_threads(stem, cap):
    tok = threads_token()
    c = http("POST", f"{THREADS}/{THREADS_ID}/threads",
             {"media_type": "VIDEO", "video_url": video_url(stem), "text": cap["threads"], "access_token": tok})
    cid = c["id"]
    for _ in range(60):
        time.sleep(15)
        s = get(f"{THREADS}/{cid}", {"fields": "status,error_message", "access_token": tok})
        if s.get("status") == "FINISHED":
            break
        if s.get("status") in ("ERROR", "EXPIRED"):
            raise ApiError(f"Threads processing {s.get('status')}: {s.get('error_message')}")
    else:
        raise ApiError("Threads processing took too long")
    return http("POST", f"{THREADS}/{THREADS_ID}/threads_publish", {"creation_id": cid, "access_token": tok})["id"]


POSTERS = {"facebook": post_facebook, "instagram": post_instagram, "threads": post_threads}


def read_plan():
    with open(PLAN, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in FIELDS:
            r.setdefault(k, "")
    return rows


def write_plan(rows):
    rows.sort(key=lambda r: (r["date"], r["time"], list(POSTERS).index(r["platform"])))
    with open(PLAN, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})


def slot(r):
    return dt.datetime.fromisoformat(f"{r['date']}T{r['time']}")


def run():
    if not os.path.exists(os.path.join(HERE, "LIVE")):
        print("Cloud posting is switched off (no autopost/LIVE file). Nothing to do.")
        return
    if not os.environ.get("FB_PAGE_TOKEN") or not (os.environ.get("THREADS_TOKEN") or os.path.exists(TOKEN_ENC)):
        print("Logins are not saved in GitHub Secrets yet. Nothing to do.")
        return
    caps = json.load(open(CAPS, encoding="utf-8"))
    rows = read_plan()
    t = now()
    for p, poster in POSTERS.items():
        due = sorted([r for r in rows if r["platform"] == p and r["status"] == "planned" and slot(r) <= t], key=slot)
        fresh = []
        for r in due:
            if t - slot(r) > dt.timedelta(hours=MAX_LATE_HOURS):
                r["status"], r["note"] = "missed", "more than 20 hours late"
                log(f"{p}: {r['short']} skipped (more than {MAX_LATE_HOURS} hours late)")
            else:
                fresh.append(r)
        write_plan(rows)
        if not fresh:
            continue
        last = [dt.datetime.fromisoformat(r["posted_at"]) for r in rows
                if r["platform"] == p and r["status"] == "posted" and r["posted_at"]]
        if last and t - max(last) < dt.timedelta(minutes=MIN_GAP_MIN):
            continue
        r = fresh[0]
        att = int(r.get("attempts") or 0)
        if att and r.get("last_try") and t - dt.datetime.fromisoformat(r["last_try"]) < dt.timedelta(minutes=30 * att):
            continue
        stem = r["short"]
        if stem not in caps:
            r["status"], r["note"] = "skipped", "no caption/video for this name"
            log(f"{p}: {stem} skipped, unknown Short")
            write_plan(rows)
            continue
        try:
            log(f"{p}: posting {stem} (slot {r['date']} {r['time']})")
            pid = poster(stem, caps[stem])
            r.update(status="posted", post_id=str(pid), posted_at=now().isoformat(timespec="seconds"), note="")
            log(f"{p}: posted {stem} -> {pid}")
        except Exception as e:
            att += 1
            r.update(attempts=str(att), last_try=now().isoformat(timespec="seconds"), note=clean(e)[:300])
            log(f"{p}: FAILED {stem} (try {att}/{MAX_TRIES}): {e}")
            if att >= MAX_TRIES:
                r["status"] = "failed"
                FAILED_HARD.append(f"{p} {stem}")
        write_plan(rows)
    if FAILED_HARD:
        print("Gave up on: " + ", ".join(FAILED_HARD))
        sys.exit(1)          # marks the run red, so GitHub emails you


def test():
    ok = True
    try:
        pg = get(f"{GRAPH}/{PAGE_ID}", {"fields": "name", "access_token": os.environ["FB_PAGE_TOKEN"]})
        log(f"test: Facebook Page OK ({pg.get('name')})")
        ig = get(f"{GRAPH}/{IG_ID}", {"fields": "username", "access_token": os.environ["FB_PAGE_TOKEN"]})
        log(f"test: Instagram OK (@{ig.get('username')})")
    except Exception as e:
        ok = False
        log(f"test: Facebook/Instagram login problem: {e}")
    try:
        me = get(f"{THREADS}/me", {"fields": "username", "access_token": threads_token()})
        log(f"test: Threads OK (@{me.get('username')})")
    except Exception as e:
        ok = False
        log(f"test: Threads login problem: {e}")
    # full dry run with a real Short: upload everywhere, publish nowhere
    stem, tok = "Best05_Captain_Of_Your_Ship", os.environ.get("FB_PAGE_TOKEN", "")
    try:
        start = http("POST", f"{GRAPH}/{PAGE_ID}/video_reels", {"upload_phase": "start", "access_token": tok})
        req = urllib.request.Request(start["upload_url"], method="POST",
                                     headers={"Authorization": f"OAuth {tok}", "file_url": video_url(stem)})
        with urllib.request.urlopen(req, timeout=600) as r:
            up = json.loads(r.read() or b"{}")
        log(f"test: Facebook video upload from GitHub {'OK' if up.get('success', True) else up}")
        http("DELETE", f"{GRAPH}/{start['video_id']}?access_token={urllib.parse.quote(tok)}")
    except Exception as e:
        ok = False
        log(f"test: Facebook video upload problem: {e}")
    for name, url, params, poll in (
        ("Instagram", f"{GRAPH}/{IG_ID}/media",
         {"media_type": "REELS", "video_url": video_url(stem), "caption": "test", "access_token": tok},
         lambda cid: get(f"{GRAPH}/{cid}", {"fields": "status_code", "access_token": tok}).get("status_code")),
        ("Threads", f"{THREADS}/{THREADS_ID}/threads",
         {"media_type": "VIDEO", "video_url": video_url(stem), "text": "test", "access_token": threads_token()},
         lambda cid: get(f"{THREADS}/{cid}", {"fields": "status", "access_token": threads_token()}).get("status"))):
        try:
            cid = http("POST", url, params)["id"]
            st = "IN_PROGRESS"
            for _ in range(40):
                time.sleep(10)
                st = poll(cid)
                if st not in ("IN_PROGRESS", None):
                    break
            log(f"test: {name} video processing from GitHub: {st} (not published)")
            ok = ok and st == "FINISHED"
        except Exception as e:
            ok = False
            log(f"test: {name} video problem: {e}")
    log("test: ALL OK" if ok else "test: something needs fixing (see above)")
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    {"run": run, "test": test}[sys.argv[1] if len(sys.argv) > 1 else "run"]()
