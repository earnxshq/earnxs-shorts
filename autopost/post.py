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
LATE_LIMIT_MIN = 90                 # later than this: do not post at a bad hour, move the Short to the next good slot
MAX_REQUEUES = 2                    # a Short that keeps failing is moved this many times, then marked failed
MIN_GAP_MIN = 45
MAX_TRIES = 3

SECRETS = [os.environ.get(k, "") for k in ("FB_PAGE_TOKEN", "THREADS_TOKEN", "STATE_KEY", "X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET", "BUFFER_API_KEY", "BUNDLE_SOCIAL_API_KEY", "BUNDLE_TEAM_ID")]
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
def cover_url(stem):
    """Cover image for the Short: covers/<name>.jpg in this repo (the Short's own opening cover card)."""
    return f"{VIDEO_BASE}/covers/{urllib.parse.quote(stem)}.jpg"


def video_url(stem):
    return f"{VIDEO_BASE}/{urllib.parse.quote(stem)}.mp4"


def fb_set_cover(vid, stem, tok):
    """Facebook picks a random frame as the Reel cover; replace it with the Short's own cover card."""
    with urllib.request.urlopen(cover_url(stem), timeout=60) as r:
        img = r.read()
    b = "earnxsCoverBoundary"
    body = (f"--{b}\r\nContent-Disposition: form-data; name=\"is_preferred\"\r\n\r\ntrue\r\n"
            f"--{b}\r\nContent-Disposition: form-data; name=\"access_token\"\r\n\r\n{tok}\r\n"
            f"--{b}\r\nContent-Disposition: form-data; name=\"source\"; filename=\"cover.jpg\"\r\n"
            f"Content-Type: image/jpeg\r\n\r\n").encode() + img + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(f"{GRAPH}/{vid}/thumbnails", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise ApiError(f"Facebook cover HTTP {e.code}: {e.read()[:400].decode('utf-8', 'replace')}")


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
        try:
            s = get(f"{GRAPH}/{vid}", {"fields": "status", "access_token": tok}).get("status", {})
        except Exception as e:                  # already published: never retry the post over a status check
            print(f"facebook: status check problem: {clean(e)[:200]}")
            continue
        if s.get("video_status") in ("ready", "published") or (s.get("publishing_phase") or {}).get("status") == "complete":
            break
        if s.get("video_status") == "error" or (s.get("processing_phase") or {}).get("status") == "error":
            raise ApiError(f"Facebook processing error: {s}")
    try:
        fb_set_cover(vid, stem, tok)
    except Exception as e:                      # the Reel is live either way; only the cover failed
        log(f"facebook: cover not set for {stem}: {clean(e)[:200]}")
    return vid


def post_instagram(stem, cap):
    tok = os.environ["FB_PAGE_TOKEN"]
    c = http("POST", f"{GRAPH}/{IG_ID}/media",
             {"media_type": "REELS", "video_url": video_url(stem), "caption": cap["instagram"],
              "share_to_feed": "true", "cover_url": cover_url(stem), "access_token": tok})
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
    pid = http("POST", f"{THREADS}/{THREADS_ID}/threads_publish", {"creation_id": cid, "access_token": tok})["id"]
    if cap.get("threads_reply"):          # link test: some posts carry the YouTube link in a reply under the post
        for attempt in range(3):
            try:
                time.sleep(20)
                r = http("POST", f"{THREADS}/{THREADS_ID}/threads",
                         {"media_type": "TEXT", "text": cap["threads_reply"], "reply_to_id": pid, "access_token": tok})
                http("POST", f"{THREADS}/{THREADS_ID}/threads_publish", {"creation_id": r["id"], "access_token": tok})
                log(f"threads: link reply added under {stem}")
                break
            except Exception as e:      # the post itself is already live; never fail it over the reply
                log(f"threads: link reply attempt {attempt + 1} failed for {stem}: {e}")
    return pid


POSTERS = {"facebook": post_facebook, "instagram": post_instagram, "threads": post_threads}


# ------------------------------------------------------------------ X (pay per post: about $0.015 each, no links)
import base64, hashlib, hmac, uuid
import http.client as httpclient


def _pct(s):
    return urllib.parse.quote(str(s), safe="~")


def _xkeys():
    return {k: os.environ.get(k, "") for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")}


def _oauth(method, url, query):
    k = _xkeys()
    o = {"oauth_consumer_key": k["X_API_KEY"], "oauth_nonce": uuid.uuid4().hex, "oauth_signature_method": "HMAC-SHA1",
         "oauth_timestamp": str(int(time.time())), "oauth_token": k["X_ACCESS_TOKEN"], "oauth_version": "1.0"}
    pairs = sorted((_pct(a), _pct(b)) for a, b in list(query.items()) + list(o.items()))
    base = "&".join([method.upper(), _pct(url), _pct("&".join(f"{a}={b}" for a, b in pairs))])
    key = f"{_pct(k['X_API_SECRET'])}&{_pct(k['X_ACCESS_SECRET'])}"
    o["oauth_signature"] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join(f'{_pct(a)}="{_pct(b)}"' for a, b in sorted(o.items()))


def xreq(method, url, query=None, json_body=None, multipart=None):
    query = query or {}
    full = url + ("?" + urllib.parse.urlencode(query) if query else "")
    headers = {"Authorization": _oauth(method, url, query)}
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    if multipart is not None:
        b = "----earnxs" + uuid.uuid4().hex
        parts = []
        for name, (val, is_file) in multipart.items():
            parts.append(f"--{b}\r\n".encode())
            if is_file:
                parts.append(f'Content-Disposition: form-data; name="{name}"; filename="blob"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode())
                parts.append(val)
            else:
                parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n{val}'.encode())
            parts.append(b"\r\n")
        parts.append(f"--{b}--\r\n".encode())
        data = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={b}"
    req = urllib.request.Request(full, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise ApiError(f"X HTTP {e.code}: {e.read()[:400].decode('utf-8', 'replace')}")
    return json.loads(raw) if raw.strip() else {}


def post_x(stem, cap):
    import tempfile
    path = os.path.join(tempfile.gettempdir(), stem + ".mp4")
    with urllib.request.urlopen(video_url(stem), timeout=300) as r, open(path, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    size = os.path.getsize(path)
    up = "https://api.x.com/2/media/upload"
    init = xreq("POST", f"{up}/initialize", json_body={"media_type": "video/mp4", "total_bytes": size,
                                                        "media_category": "tweet_video"})
    mid = (init.get("data") or init)["id"]
    with open(path, "rb") as f:
        i = 0
        while True:
            chunk = f.read(4 * 1024 * 1024)
            if not chunk:
                break
            xreq("POST", f"{up}/{mid}/append", multipart={"segment_index": (str(i), False), "media": (chunk, True)})
            i += 1
    info = (xreq("POST", f"{up}/{mid}/finalize").get("data") or {}).get("processing_info")
    waited = 0
    while info and info.get("state") in ("pending", "in_progress") and waited < 900:
        w = int(info.get("check_after_secs", 5))
        time.sleep(w)
        waited += w
        info = (xreq("GET", up, query={"command": "STATUS", "media_id": mid}).get("data") or {}).get("processing_info")
    if info and info.get("state") == "failed":
        raise ApiError(f"X video processing failed: {info.get('error')}")
    tw = xreq("POST", "https://api.x.com/2/tweets", json_body={"text": cap["x"], "media": {"media_ids": [str(mid)]}})
    return (tw.get("data") or {}).get("id", "")


POSTERS["x"] = post_x


# ------------------------------------------------------------------ TikTok (through Buffer, which TikTok has approved)
BUFFER = "https://api.buffer.com"
# GitHub starts scheduled runs hours late, so no run relies on being started on time. Any run that
# starts within WATCH_HOURS of a slot stays alive, posts on the minute, and hands over to a new run
# before GitHub's 6-hour job limit.
WATCH_HOURS = 12
RUN_CAP_MIN = 320
POLL_SEC = 300                   # while waiting, look at the plan again this often
BUFFER_PLATFORMS = ("tiktok", "linkedin")
TIKTOK_LEAD_HOURS = 20              # hand posts to Buffer / bundle.social this long ahead; they publish on time themselves
CURRENT_SLOT = {}


def breq(query, variables=None):
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = urllib.request.Request(BUFFER, data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + os.environ.get("BUFFER_API_KEY", "")})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            out = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:400]
        if e.code == 401:
            raise ApiError("Buffer HTTP 401: API token rejected (UNAUTHENTICATED). Refresh BUFFER_API_KEY in GitHub Actions secrets, then rerun the test.")
        raise ApiError(f"Buffer HTTP {e.code}: {detail}")
    if out.get("errors"):
        raise ApiError("Buffer: " + "; ".join(x.get("message", "") for x in out["errors"])[:400])
    return out.get("data") or {}


_BUFFER_CHANNELS = None


def buffer_channels():
    global _BUFFER_CHANNELS
    if _BUFFER_CHANNELS is None:
        _BUFFER_CHANNELS = []
        orgs = breq("query { account { organizations { id name } } }")["account"]["organizations"]
        for o in orgs:
            _BUFFER_CHANNELS += breq("query($id: OrganizationId!) { channels(input: {organizationId: $id}) { id name service } }",
                                     {"id": o["id"]})["channels"]
    return _BUFFER_CHANNELS


def buffer_channel(service):
    for c in buffer_channels():
        if c.get("service", "").lower() == service:
            return c
    return None


def tiktok_channel():
    c = buffer_channel("tiktok")
    if not c:
        raise ApiError("no TikTok channel connected in Buffer")
    return c


def buffer_post(service, text, stem, extra_video_meta=None):
    ch = buffer_channel(service)
    if not ch:
        raise ApiError(f"no {service} channel connected in Buffer")
    due = max(CURRENT_SLOT.get("slot") or now(), now() + dt.timedelta(minutes=10))
    due_utc = (due - dt.timedelta(hours=UTC_OFFSET)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    q = """mutation($input: CreatePostInput!) { createPost(input: $input) {
      ... on PostActionSuccess { post { id } }
      ... on MutationError { message } } }"""
    video = {"url": video_url(stem)}
    if extra_video_meta:
        video["metadata"] = extra_video_meta
    inp = {"text": text, "channelId": ch["id"], "schedulingType": "automatic", "mode": "customScheduled",
           "dueAt": due_utc, "assets": [{"video": video}]}
    res = breq(q, {"input": inp})["createPost"]
    if not (res.get("post") or {}).get("id"):
        raise ApiError("Buffer refused the post: " + str(res.get("message")))
    post_id = res["post"]["id"]
    log(f"buffer: accepted {service} {stem}; scheduled for {due:%Y-%m-%d %H:%M} PKT (ID {post_id})")
    return post_id


def post_tiktok(stem, cap):
    return buffer_post("tiktok", cap["tiktok"], stem, {"thumbnailOffset": 500})


def post_linkedin(stem, cap):
    return buffer_post("linkedin", cap["linkedin"], stem)


POSTERS["tiktok"] = post_tiktok
POSTERS["linkedin"] = post_linkedin
# ------------------------------------------------------------------ Snapchat (via bundle.social API)
BUNDLE_BASE = "https://api.bundle.social"
SNAPCHAT_PLATFORMS = ("snapchat",)
PROVIDER_PLATFORMS = BUFFER_PLATFORMS + SNAPCHAT_PLATFORMS
_BUNDLE_TEAM_ID = None



def _snap_ready():
    return bool(
        os.environ.get("BUNDLE_SOCIAL_API_KEY", "").strip()
        and os.environ.get("BUNDLE_TEAM_ID", "").strip()
    )






def bsocial_req(method, path, body=None):
    url = f"{BUNDLE_BASE}{path}"
    data = json.dumps(body).encode() if body is not None else None

    headers = {
        "x-api-key": os.environ.get("BUNDLE_SOCIAL_API_KEY", ""),
        "User-Agent": "EarnXS-AutoPost/1.0",
    }

    if data is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise ApiError(f"bundle.social HTTP {e.code}: {e.read()[:400].decode('utf-8', 'replace')}")
    return json.loads(raw) if raw.strip() else {}


def _bundle_team_id():
    global _BUNDLE_TEAM_ID

    if _BUNDLE_TEAM_ID:
        return _BUNDLE_TEAM_ID

    team_id = os.environ.get("BUNDLE_TEAM_ID", "").strip()

    if not team_id:
        raise ApiError("BUNDLE_TEAM_ID GitHub Secret is missing")

    _BUNDLE_TEAM_ID = team_id
    return _BUNDLE_TEAM_ID


def _snap_reference_key(stem):
    # Stable across retries: Bundle.social returns the original post on duplicate referenceKey.
    scheduled = CURRENT_SLOT.get("slot")
    slot_text = scheduled.isoformat(timespec="minutes") if scheduled else "unslotted"
    digest = hashlib.sha256(f"snapchat|{stem}|{slot_text}".encode()).hexdigest()[:32]
    return "earnxs-" + digest


def post_snapchat(stem, cap):
    team_id = _bundle_team_id()
    reference_key = _snap_reference_key(stem)
    up = bsocial_req("POST", "/api/v1/upload/from-url", {
        "teamId": team_id,
        "url": video_url(stem),
    })
    upload_id = up.get("id") or (up.get("data") or {}).get("id")
    if not upload_id:
        raise ApiError(f"bundle.social upload returned no id: {up}")
    description = (cap.get("snapchat") or cap.get("tiktok") or cap.get("title") or stem)[:160]
    due = max(CURRENT_SLOT.get("slot") or now(), now() + dt.timedelta(minutes=2))
    post_date = (due - dt.timedelta(hours=UTC_OFFSET)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    payload = {
        "teamId": team_id,
        "title": cap.get("title") or stem,
        "postDate": post_date,
        "status": "SCHEDULED",
        "referenceKey": reference_key,
        "socialAccountTypes": ["SNAPCHAT"],
        "data": {
            "SNAPCHAT": {
                "type": "SPOTLIGHT",
                "description": description,
                "skipSaveToProfile": False,
                "uploadIds": [upload_id],
            }
        },
    }
    try:
        res = bsocial_req("POST", "/api/v1/post", payload)
    except ApiError as e:
        # A timed-out create can be retried safely with the same referenceKey.
        if "HTTP 409" not in str(e):
            raise
        res = bsocial_req("GET", "/api/v1/post/reference-key/" + urllib.parse.quote(reference_key, safe=""))
    pid = res.get("id") or (res.get("data") or {}).get("id")
    if not pid:
        raise ApiError(f"bundle.social post returned no id: {res}")
    log(f"snapchat: accepted Spotlight {stem}; provider status will be checked (ID {pid})")
    return str(pid)


POSTERS["snapchat"] = post_snapchat
# ------------------------------------------------------------------
# Snapchat LIVE TEST — publishes one real Public Profile Story
# ------------------------------------------------------------------

def snapchat_live_test():
    if not _snap_ready():
        raise ApiError("BUNDLE_SOCIAL_API_KEY secret is missing")

    stem = "Best05_Captain_Of_Your_Ship"
    description = "EarnXS Snapchat Spotlight test. Checking live publishing. Please ignore."[:160]

    log("snapchat-test: starting live Spotlight test")

    team_id = _bundle_team_id()
    log("snapchat-test: bundle.social team connected")

    up = bsocial_req("POST", "/api/v1/upload/from-url", {
        "teamId": team_id,
        "url": video_url(stem),
    })

    upload_id = up.get("id") or (up.get("data") or {}).get("id")

    if not upload_id:
        raise ApiError(f"Snapchat test upload returned no ID: {up}")

    log("snapchat-test: video upload accepted")

    reference_key = "earnxs-snapchat-test-" + uuid.uuid4().hex

    res = bsocial_req("POST", "/api/v1/post", {
        "teamId": team_id,
        "title": "EarnXS Snapchat Live Test",
        "postDate": dt.datetime.now(dt.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z"
        ),
        "status": "SCHEDULED",
        "referenceKey": reference_key,
        "socialAccountTypes": ["SNAPCHAT"],
        "data": {
            "SNAPCHAT": {
                "type": "SPOTLIGHT",
                "description": description,
                "skipSaveToProfile": False,
                "uploadIds": [upload_id],
            }
        },
    })

    pid = res.get("id") or (res.get("data") or {}).get("id")

    if not pid:
        raise ApiError(f"Snapchat test post returned no ID: {res}")

    log(f"snapchat-test: Spotlight submitted; post ID {pid}")

    for attempt in range(36):
        time.sleep(5)

        status_data = bsocial_req(
            "GET",
            f"/api/v1/post/{urllib.parse.quote(str(pid), safe='')}"
        )

        post_data = status_data.get("data") or status_data
        status = str(post_data.get("status", "")).upper()

        log(
            f"snapchat-test: status check "
            f"{attempt + 1}/36: {status}"
        )

        if status == "POSTED":
            log("snapchat-test: SUCCESS — Snapchat Spotlight published")
            return

        if status == "ERROR":
            raise ApiError(f"Snapchat Spotlight failed: {post_data}")

    raise ApiError(
        "Spotlight was accepted by bundle.social, but publication "
        f"was not confirmed within 3 minutes. Post ID: {pid}"
    )


def platform_block_reason(platform):
    """Return a clear reason when a platform cannot be processed; never silently skip it."""
    if platform in ("facebook", "instagram") and not os.environ.get("FB_PAGE_TOKEN"):
        return "FB_PAGE_TOKEN secret is missing"
    if platform == "threads" and not (os.environ.get("THREADS_TOKEN") or os.path.exists(TOKEN_ENC)):
        return "THREADS_TOKEN is missing and no encrypted Threads token is available"
    if platform == "x":
        missing = [k for k, v in _xkeys().items() if not v]
        if missing:
            return "missing GitHub Secrets: " + ", ".join(missing)
    if platform in BUFFER_PLATFORMS:
        if not os.environ.get("BUFFER_API_KEY"):
            return "BUFFER_API_KEY secret is missing"
        try:
            if not buffer_channel(platform):
                return f"no {platform} channel connected in Buffer"
        except Exception as e:
            return f"could not verify Buffer {platform} channel: {clean(e)[:180]}"
    if platform == "snapchat" and not _snap_ready():
        return "BUNDLE_SOCIAL_API_KEY or BUNDLE_TEAM_ID secret is missing"
    return ""


def _provider_post_status(row):
    platform, post_id = row["platform"], row.get("post_id", "").strip()
    if not post_id:
        raise ApiError("submission has no provider post ID")
    if platform in BUFFER_PLATFORMS:
        q = 'query { post(input: {id: ' + json.dumps(post_id) + '}) { id status sentAt externalLink } }'
        post = breq(q).get("post")
        if not post:
            raise ApiError("Buffer returned no post for stored ID")
        return str(post.get("status") or "").lower(), post
    if platform == "snapchat":
        result = bsocial_req("GET", "/api/v1/post/" + urllib.parse.quote(post_id, safe=""))
        details = result.get("data") or result
        return str(details.get("status") or "").lower(), details
    raise ApiError(f"no provider status checker for {platform}")


def reconcile_submitted(rows):
    """Mark provider-accepted posts published only after a final provider confirmation."""
    checked = 0
    for row in rows:
        if row.get("status") != "submitted" or row.get("platform") not in BUFFER_PLATFORMS + SNAPCHAT_PLATFORMS:
            continue
        if checked >= 10:
            break
        due_at = slot(row)
        if now() < due_at + dt.timedelta(minutes=5):
            continue
        last_check = row.get("last_try", "").strip()
        if last_check:
            try:
                if now() - dt.datetime.fromisoformat(last_check) < dt.timedelta(minutes=20):
                    continue
            except ValueError:
                pass
        checked += 1
        try:
            status, details = _provider_post_status(row)
            row["last_try"] = now().isoformat(timespec="seconds")
            if status in ("sent", "posted"):
                # Bundle's overall POSTED state is final; Snapchat's platform state should also be PUBLISHED when present.
                snap_state = ((details.get("externalData") or {}).get("SNAPCHAT") or {}).get("status")
                if row["platform"] == "snapchat" and snap_state and snap_state != "PUBLISHED":
                    status = "processing"
                else:
                    row["status"] = "posted"
                    row["note"] = ""
                    link = details.get("externalLink")
                    log(f'{row["platform"]}: provider confirms publication for {row["short"]}' + (f" ({link})" if link else ""))
                    continue
            if status in ("error", "deleted", "draft", "needs_approval"):
                detail = details.get("error") or details.get("errorsVerbose") or ""
                row["status"] = "failed"
                row["note"] = f"provider final status: {status}; {str(detail)[:160]} inspect post {row['post_id']}"
                FAILED_HARD.append(f'{row["platform"]} {row["short"]} provider status {status}')
                log(f'{row["platform"]}: FAILED after submission for {row["short"]}: {row["note"]}')
                if status == "error":
                    requeue(rows, row, "provider could not publish it")
            elif status in ("scheduled", "sending", "processing", "retrying", "review", "media_uploaded", "media_processing", ""):
                age = now() - due_at
                limit = dt.timedelta(hours=2) if status in ("sending", "processing", "retrying", "review", "media_uploaded", "media_processing") else dt.timedelta(minutes=45)
                if age > limit:
                    row["note"] = f"provider still reports {status or 'unknown'} {int(age.total_seconds() // 60)} minutes after scheduled time; inspect post {row['post_id']}"
                    alert = f'{row["platform"]} {row["short"]} not published yet'
                    if alert not in FAILED_HARD:
                        FAILED_HARD.append(alert)
                    log(f'{row["platform"]}: ALERT {row["short"]}: {row["note"]}')
                else:
                    row["note"] = f"provider status: {status or 'unknown'}; awaiting final publication confirmation"
                    log(f'{row["platform"]}: {row["short"]} still {status or "unknown"}; will check again')
            else:
                row["note"] = f"unrecognised provider status: {status}; awaiting manual review"
                FAILED_HARD.append(f'{row["platform"]} {row["short"]} unrecognised provider status')
                log(f'{row["platform"]}: ALERT {row["short"]}: {row["note"]}')
        except Exception as e:
            row["last_try"] = now().isoformat(timespec="seconds")
            row["note"] = "status check failed: " + clean(e)[:220]
            FAILED_HARD.append(f'{row["platform"]} {row["short"]} status check failed')
            log(f'{row["platform"]}: status check FAILED for {row["short"]}: {clean(e)[:250]}')
    write_plan(rows)


def read_plan():
    with open(PLAN, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in FIELDS:
            r.setdefault(k, "")
    return rows


def plan_validation_errors(rows, caps):
    errors = []
    allowed_statuses = {"planned", "submitted", "posted", "failed", "missed", "skipped", "hold"}
    for number, row in enumerate(rows, start=2):
        platform, stem, status = row.get("platform", ""), row.get("short", ""), row.get("status", "")
        if platform not in POSTERS:
            errors.append(f"line {number}: unsupported platform {platform!r}")
            continue
        if status not in allowed_statuses:
            errors.append(f"line {number}: unsupported status {status!r}")
        try:
            slot(row)
        except Exception:
            errors.append(f"line {number}: invalid date/time {row.get('date')} {row.get('time')}")
        if status == "planned":
            caption = caps.get(stem, {})
            required = caption.get(platform)
            if platform == "snapchat":
                required = required or caption.get("tiktok") or caption.get("title")
            if not required or not str(required).strip():
                errors.append(f"line {number}: missing {platform} caption for {stem}")
        if status == "submitted" and not row.get("post_id", "").strip():
            errors.append(f"line {number}: submitted row has no provider post ID ({platform} {stem})")
    return errors


def validate():
    rows = read_plan()
    with open(CAPS, encoding="utf-8") as f:
        caps = json.load(f)
    errors = plan_validation_errors(rows, caps)
    counts = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    print("EarnXS AutoPost validation")
    print(f"Rows: {len(rows)} | " + " | ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    if errors:
        for issue in errors:
            print("ERROR: " + issue)
        sys.exit(1)
    print("PASS: schedule, statuses, provider IDs and planned captions are consistent.")


def write_plan(rows):
    platform_order = {name: i for i, name in enumerate(POSTERS)}
    rows.sort(key=lambda r: (r["date"], r["time"], platform_order.get(r["platform"], 999)))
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
    caps = json.load(open(CAPS, encoding="utf-8"))
    rows = read_plan()
    errors = plan_validation_errors(rows, caps)
    if errors:
        for issue in errors:
            log("PLAN VALIDATION ERROR: " + issue)
        sys.exit(1)
    started = time.time()
    hand_over = False
    while True:
        wait = POLL_SEC
        try:
            git_sync()                          # picks up edits made to the plan while waiting
            caps = json.load(open(CAPS, encoding="utf-8"))
            rows = read_plan()
            reconcile_submitted(rows)
            post_due(caps, rows)
            git_sync()
            t = now()
            nxt = next_wake(rows, t)
            if nxt is None:
                break
            wait = min(POLL_SEC, max(5, (nxt - t).total_seconds() + 2))
        except Exception as e:                  # one bad pass must not end the watch
            log(f"run: problem in this pass, trying again: {clean(e)[:250]}")
        if time.time() - started + wait > RUN_CAP_MIN * 60:
            hand_over = True
            break
        time.sleep(wait)
    git_sync()
    if hand_over and os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write("hand_over=yes\n")
    if FAILED_HARD:
        print("Gave up on: " + ", ".join(FAILED_HARD))
        sys.exit(1)          # marks the run red, so GitHub emails you


def next_wake(rows, t):
    """Next moment this run is needed, or None when nothing is coming up within WATCH_HOURS."""
    times = []
    for r in rows:
        p = r["platform"]
        if p not in POSTERS:
            continue
        if r["status"] == "planned" and not platform_block_reason(p):
            lead = dt.timedelta(hours=TIKTOK_LEAD_HOURS if p in PROVIDER_PLATFORMS else 0)
            at = slot(r) - lead
            # a late row is waiting for a retry or the gap between two posts; the next pass handles it
            times.append(at if at > t else t + dt.timedelta(seconds=POLL_SEC))
        elif r["status"] == "submitted" and dt.timedelta(0) <= t - slot(r) < dt.timedelta(hours=1):
            times.append(t + dt.timedelta(seconds=POLL_SEC))       # stay until the provider confirms it
    times = [x for x in times if x - t <= dt.timedelta(hours=WATCH_HOURS)]
    return min(times) if times else None


def git_sync():
    """Save progress to the repository straight after every post, so a stopped run can never post twice."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    root = os.path.dirname(HERE)

    def git(*a):
        return subprocess.run(["git", "-C", root, *a], capture_output=True, text=True)
    git("config", "user.name", "EarnXS AutoPost")
    git("config", "user.email", "earnxshq@users.noreply.github.com")
    for f in (PLAN, LOG, STATE, TOKEN_ENC):
        if os.path.exists(f):
            git("add", f)
    if git("diff", "--cached", "--quiet").returncode:
        git("commit", "-m", f"AutoPost run {dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%MZ}")
    for i in range(5):
        # in a rebase "theirs" is this run's own commit: its record of what was posted wins
        pulled = git("pull", "--rebase", "-X", "theirs", "-q")
        if pulled.returncode:
            git("rebase", "--abort")
        elif not git("rev-list", "@{u}..HEAD").stdout.strip() or git("push", "-q").returncode == 0:
            return
        time.sleep(5 * (i + 1))
    print("git: could not sync now, will try again")


SAME_DAY_PAIR = {"snapchat", "linkedin"}      # these two share the same Short on the same day by design


def _clash(rows, platform, short, date, ignore=()):
    """True when another platform already shows this Short on that day."""
    for r in rows:
        if r["platform"] == platform or r["short"] != short or r["date"] != date or any(r is x for x in ignore):
            continue
        if {platform, r["platform"]} == SAME_DAY_PAIR or r["status"] in ("hold", "skipped", "missed", "failed"):
            continue
        return True
    return False


# Pakistan time; every platform posts inside the 6-9 pm audience window (decided 2 Jan 2027)
SLOT_TIMES = {"linkedin": "18:00", "threads": "18:30", "snapchat": "19:00", "x": "19:30",
              "instagram": "20:00", "facebook": "20:30", "tiktok": "20:45"}


def _free_day(rows, platform, short, first, last=None):
    day = first
    while last is None or day <= last:
        taken = any(r["platform"] == platform and r["date"] == str(day)
                    and r["status"] in ("planned", "submitted", "posted") for r in rows)
        if not taken and not _clash(rows, platform, short, str(day)):
            return day
        day += dt.timedelta(days=1)
    return None


def requeue(rows, row, why):
    """Move a missed Short into the platform's next good slot, still one Short a day.

    An empty day in the next 3 days is used first. Otherwise the missed Short takes the nearest
    planned slot, and the Short that was there moves to the first empty day."""
    p, short, t = row["platform"], row["short"], now()
    st = load_state()
    moved = st.setdefault("moved", {})
    count = int(moved.get(f"{p}|{short}", 0))
    if count >= MAX_REQUEUES:
        row["status"], row["note"] = "failed", f"{why}; already moved {count} times"
        FAILED_HARD.append(f"{p} {short}")
        log(f"{p}: {short} FAILED for good: {row['note']}")
        return False
    old = f"{row['date']} {row['time']}"
    row["status"] = "moving"                     # its old day no longer counts
    today = t.date()
    target = None
    day = _free_day(rows, p, short, today, today + dt.timedelta(days=3))
    if day:
        target = (str(day), SLOT_TIMES[p])
        if dt.datetime.fromisoformat("T".join(target)) < t + dt.timedelta(minutes=15):
            day = _free_day(rows, p, short, today + dt.timedelta(days=1), today + dt.timedelta(days=3))
            target = (str(day), SLOT_TIMES[p]) if day else None
    if not target:
        for other in sorted((r for r in rows if r["platform"] == p and r["status"] == "planned"
                             and slot(r) > t + dt.timedelta(minutes=15)), key=slot):
            if r_moved(other) or _clash(rows, p, short, other["date"]):
                continue
            target = (other["date"], other["time"])
            other["status"] = "moving"
            free = _free_day(rows, p, other["short"], slot(other).date() + dt.timedelta(days=1))
            other.update(date=str(free), time=SLOT_TIMES[p], status="planned", attempts="0", last_try="")
            log(f"{p}: {other['short']} makes room, now {other['date']} {other['time']}")
            break
    if not target:
        free = _free_day(rows, p, short, today + dt.timedelta(days=1))
        target = (str(free), SLOT_TIMES[p])
    moved[f"{p}|{short}"] = count + 1
    save_state(st)
    row.update(date=target[0], time=target[1], status="planned", post_id="", posted_at="", attempts="0",
               last_try="", note=f"moved {count + 1}x from {old}: {why}"[:200])
    log(f"{p}: {short} moved from {old} to {row['date']} {row['time']} ({why})")
    return True


def r_moved(r):
    return r.get("note", "").startswith("moved ")


def _effective(r):
    """When a handed-over or posted row really appears."""
    return max(slot(r), dt.datetime.fromisoformat(r["posted_at"]))


def post_due(caps, rows):
    t = now()
    for p, poster in POSTERS.items():
        blocked = platform_block_reason(p)
        if blocked:
            if any(r["platform"] == p and r["status"] == "planned" for r in rows):
                message = f"{p} blocked: {blocked}"
                if message not in FAILED_HARD:
                    log(f"{p}: BLOCKED — {blocked}")
                    FAILED_HARD.append(message)
            continue
        lead = dt.timedelta(hours=TIKTOK_LEAD_HOURS if p in PROVIDER_PLATFORMS else 0)
        due = sorted([r for r in rows if r["platform"] == p and r["status"] == "planned" and slot(r) - lead <= t], key=slot)
        fresh = []
        for r in due:
            if t - slot(r) > dt.timedelta(minutes=LATE_LIMIT_MIN):
                requeue(rows, r, "missed its time")
            else:
                fresh.append(r)
        # a move can push a later row out of today's list
        fresh = [r for r in fresh if r["status"] == "planned" and slot(r) - lead <= t]
        write_plan(rows)
        if not fresh:
            continue
        gap = dt.timedelta(minutes=MIN_GAP_MIN)
        taken = [_effective(r) for r in rows if r["platform"] == p
                 and r["status"] in ("posted", "submitted") and r["posted_at"]]
        fresh = [r for r in fresh if all(abs(max(slot(r), t) - x) >= gap for x in taken)]
        if not fresh:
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
            CURRENT_SLOT["slot"] = slot(r)
            pid = poster(stem, caps[stem])
            submission_status = "submitted" if p in BUFFER_PLATFORMS or p in SNAPCHAT_PLATFORMS else "posted"
            r.update(status=submission_status, post_id=str(pid), posted_at=now().isoformat(timespec="seconds"),
                     attempts=str(att + 1), last_try="",
                     note=r["note"] if r_moved(r) else "")
            if submission_status == "submitted":
                provider = "Buffer" if p in BUFFER_PLATFORMS else "bundle.social"
                log(f"{p}: accepted by {provider} {stem} -> {pid} (publication not yet verified)")
            else:
                log(f"{p}: published {stem} -> {pid}")
        except Exception as e:
            att += 1
            r.update(attempts=str(att), last_try=now().isoformat(timespec="seconds"),
                     note=r["note"] if r_moved(r) else clean(e)[:300])
            log(f"{p}: FAILED {stem} (try {att}/{MAX_TRIES}): {e}")
            if att >= MAX_TRIES:
                r["status"] = "failed"
                FAILED_HARD.append(f"{p} {stem}")
                requeue(rows, r, "3 failed tries")
        write_plan(rows)
        git_sync()



def tiktok_retry():
    """Safely retry only the oldest overdue planned TikTok post through Buffer."""
    if not os.path.exists(os.path.join(HERE, "LIVE")):
        print("Cloud posting is switched off (no autopost/LIVE file). Nothing to do.")
        return
    if not os.environ.get("BUFFER_API_KEY"):
        raise ApiError("BUFFER_API_KEY is not configured; TikTok was not sent.")
    caps = json.load(open(CAPS, encoding="utf-8"))
    rows = read_plan()
    t = now()
    candidates = sorted(
        [r for r in rows if r["platform"] == "tiktok" and r["status"] == "planned"
         and slot(r) - dt.timedelta(hours=TIKTOK_LEAD_HOURS) <= t],
        key=slot
    )
    if not candidates:
        print("No due planned TikTok post found. Nothing was sent.")
        return
    r = candidates[0]
    age = t - slot(r)
    if age > dt.timedelta(minutes=LATE_LIMIT_MIN):
        requeue(rows, r, "missed its time")
        write_plan(rows)
        return
    if r["short"] not in caps:
        r["status"], r["note"] = "skipped", "no caption/video for this name"
        write_plan(rows)
        log(f"tiktok: {r['short']} skipped, unknown Short")
        return
    attempts = int(r.get("attempts") or 0)
    if attempts >= MAX_TRIES:
        raise ApiError(f"TikTok retry stopped: {r['short']} already reached {MAX_TRIES} attempts.")
    if attempts and r.get("last_try"):
        last_try = dt.datetime.fromisoformat(r["last_try"])
        if t - last_try < dt.timedelta(minutes=30 * attempts):
            raise ApiError(f"TikTok retry cooldown is active for {r['short']}; no post was sent.")
    CURRENT_SLOT["slot"] = slot(r)
    try:
        log(f"tiktok: targeted retry posting {r['short']} (scheduled {r['date']} {r['time']})")
        pid = post_tiktok(r["short"], caps[r["short"]])
        r.update(status="submitted", post_id=str(pid), posted_at=now().isoformat(timespec="seconds"),
                 attempts=str(attempts + 1), last_try="", note="")
        log(f"tiktok: targeted retry accepted by Buffer -> {pid} (publication not yet verified)")
    except Exception as e:
        attempts += 1
        r.update(attempts=str(attempts), last_try=now().isoformat(timespec="seconds"), note=clean(e)[:300])
        log(f"tiktok: targeted retry FAILED (try {attempts}/{MAX_TRIES}): {e}")
        if attempts >= MAX_TRIES:
            r["status"] = "failed"
        write_plan(rows)
        raise
    write_plan(rows)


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
    if all(_xkeys().values()):
        try:
            me = xreq("GET", "https://api.x.com/2/users/me")
            log(f"test: X OK (@{(me.get('data') or {}).get('username')})")
        except Exception as e:
            ok = False
            log(f"test: X login problem: {e}")
    if os.environ.get("BUFFER_API_KEY"):
        try:
            ch = tiktok_channel()
            log(f"test: Buffer API read OK, TikTok channel {ch.get('name')} ({ch.get('id')}); createPost permission not tested")
            li = buffer_channel("linkedin")
            log(f"test: Buffer LinkedIn channel: {li.get('name') + ' (' + li.get('id') + ')' if li else 'not connected yet'}")
        except Exception as e:
            ok = False
            log(f"test: Buffer/TikTok problem: {e}")
            try:
                f = breq("{ __schema { queryType { fields { name args { name type { name kind ofType { name } } } } } } }")
                log("test: Buffer query fields: " + ", ".join(
                    x["name"] + "(" + ",".join(a["name"] for a in x["args"]) + ")" for x in f["__schema"]["queryType"]["fields"])[:900])
            except Exception as e2:
                log(f"test: Buffer schema check failed: {e2}")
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
         {"media_type": "REELS", "video_url": video_url(stem), "caption": "test", "cover_url": cover_url(stem), "access_token": tok},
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


def snapcheck():
    """Read only: log what bundle.social says about recent Snapchat posts (field names and states)."""
    def shape(x, depth=0):
        if isinstance(x, dict):
            return {k: (shape(v, depth + 1) if depth < 4 else "...") for k, v in x.items()
                    if not any(w in k.lower() for w in ("token", "secret", "key", "email", "avatar", "url"))}
        if isinstance(x, list):
            return [shape(v, depth + 1) for v in x[:2]]
        return str(x)[:80]
    for r in [r for r in read_plan() if r["platform"] == "snapchat" and r["post_id"]][:4]:
        try:
            res = bsocial_req("GET", "/api/v1/post/" + urllib.parse.quote(r["post_id"], safe=""))
            log(f"snapcheck: {r['short']}: {json.dumps(shape(res))[:1500]}")
        except Exception as e:
            log(f"snapcheck: {r['short']}: {clean(e)[:300]}")


def fbcovers():
    """Set the proper cover on Facebook Reels that were already posted."""
    tok = os.environ["FB_PAGE_TOKEN"]
    for r in read_plan():
        if r["platform"] == "facebook" and r["status"] == "posted" and r["post_id"]:
            try:
                res = fb_set_cover(r["post_id"], r["short"], tok)
                log(f"facebook: cover set on {r['short']} ({res})")
            except Exception as e:
                log(f"facebook: cover FAILED on {r['short']}: {clean(e)[:250]}")


if __name__ == "__main__":
    {
        "run": run,
        "test": test,
        "validate": validate,
        "fbcovers": fbcovers,
        "snapcheck": snapcheck,
        "snapchat-test": snapchat_live_test,
        "tiktok-retry": tiktok_retry,
    }[sys.argv[1] if len(sys.argv) > 1 else "run"]()
