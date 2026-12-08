import json, os, re, sys, time, datetime
import requests

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, '..'))
VIDEO_BASE = 'https://raw.githubusercontent.com/earnxshq/earnxs-shorts/main'
STUDIO_ROOT = REPO_ROOT
TOKEN_PATH = os.path.join(HERE, 'token.json')
SCHEDULE_PATH = os.path.join(HERE, 'schedule_full.json')
STATE_PATH = os.path.join(HERE, 'state.json')
LOG_PATH = os.path.join(HERE, 'autopost_log.txt')

MAX_PER_RUN = 6  # max uploads per UTC day (counted across invocations via state.json) to stay under quota
TIME_BUDGET_SECONDS = 1500  # don't START a new upload after this many seconds, so one call never hits the 180s shell timeout
MAX_TITLE_LEN = 100       # YouTube hard limit
MAX_TAGS_CHARS = 460      # stay safely under YouTube's 500-char combined tag limit
THUMB_FRAME_SECONDS = 0.1  # extract the designed opening-cover frame, just past t=0 to avoid a black first frame
THUMB_MAX_PENDING_PER_RUN = 20  # cap thumbnails.set calls per run (50 quota units each)

def log(msg):
    line = f"[{(datetime.datetime.utcnow()+datetime.timedelta(hours=5)).strftime('%Y-%m-%d %H:%M:%S PKT')}] {msg}"
    print(line)
    with open(LOG_PATH, 'a') as f:
        f.write(line + "\n")

STOPWORDS = {"a","an","the","is","it","to","of","in","on","and","or","you","your","i","am","are","was","be"}

def slugify_words(text):
    text = text.lower()
    text = text.replace("'", "")  # Man's -> Mans, matching filename convention
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return set(w for w in text.split() if len(w) > 1)

def meaningful_words(words):
    significant = words - STOPWORDS
    return significant if significant else words

def _repo_videos():
    return [f for f in os.listdir(REPO_ROOT) if f.lower().endswith('.mp4')] or json.load(open(os.path.join(HERE, 'videos.json')))

# YouTube Shorts: 1 a day at 17:00 Pakistan time (12:00 UTC). Nothing new may be scheduled before this:
MIN_PUBLISH_UTC = "2027-01-14T12:00:00Z"


def fetch_video(name):
    """Download one Short from this repository's public copy to a temp file."""
    import tempfile
    name = os.path.basename(name)
    stem, ext = os.path.splitext(name)
    if not stem.endswith('_YT'):
        yt_name = f"{stem}_YT{ext}"
        if os.path.exists(os.path.join(REPO_ROOT, yt_name)):
            name = yt_name
        else:
            try:
                h = requests.head(f"{VIDEO_BASE}/{requests.utils.quote(yt_name)}", timeout=30, allow_redirects=True)
                if h.status_code == 200:
                    name = yt_name
            except Exception:
                pass
    local = os.path.join(REPO_ROOT, name)
    if os.path.exists(local):
        return local
    path = os.path.join(tempfile.gettempdir(), name)
    if not os.path.exists(path):
        with requests.get(f"{VIDEO_BASE}/{requests.utils.quote(name)}", stream=True, timeout=300) as r:
            r.raise_for_status()
            with open(path, 'wb') as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
    return path

def find_best_file(title):
    candidates = _repo_videos()
    title_words = meaningful_words(slugify_words(title))
    best, best_score, best_coverage = None, 0, 0.0
    for fn in candidates:
        fn_words = slugify_words(os.path.splitext(os.path.basename(fn))[0])
        overlap = title_words & fn_words
        score = len(overlap)
        coverage = score / len(title_words) if title_words else 0
        if (score, coverage) > (best_score, best_coverage):
            best_score, best_coverage, best = score, coverage, fn
    if best is None:
        return None, 0
    path = fetch_video(best)
    if best_coverage >= 0.999:
        return path, max(best_score, 2)
    return path, best_score

def refresh_access_token(tok):
    resp = requests.post('https://oauth2.googleapis.com/token', data={
        'client_id': tok['client_id'],
        'client_secret': tok['client_secret'],
        'refresh_token': tok['refresh_token'],
        'grant_type': 'refresh_token',
    })
    resp.raise_for_status()
    data = resp.json()
    tok['access_token'] = data['access_token']
    tok['obtained_at'] = time.time()
    tok['expires_in'] = data['expires_in']
    return tok

def build_tags(row):
    tags = []
    hashtag_word = row['hashtag'].lstrip('#')
    if hashtag_word:
        tags.append(hashtag_word)
    series_word = row['series'].replace(' ', '')
    if series_word:
        tags.append(series_word)
    tags += ["Shorts", "Mindset", "SuccessHabits", "Motivation", "EarnXS"]
    # dedupe case-insensitively, keep first occurrence (most specific tags come first)
    seen, deduped = set(), []
    for t in tags:
        key = t.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(t)
    # keep combined length safely under YouTube's 500-char limit, never split a tag
    out, total = [], 0
    for t in deduped:
        t = t.replace('<', '').replace('>', '')
        add_len = len(t) + 1  # +1 for the comma YouTube joins with
        if total + add_len > MAX_TAGS_CHARS:
            break
        out.append(t)
        total += add_len
    return out

def safe_title(title):
    if len(title) <= MAX_TITLE_LEN:
        return title
    log(f"  WARNING: title exceeds {MAX_TITLE_LEN} chars, truncating: '{title}'")
    return title[:MAX_TITLE_LEN - 1].rstrip() + "…"

def upload_video(tok, file_path, title, description, tags, publish_at_utc, category_id='27'):
    metadata = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": category_id,
            "defaultLanguage": "en",
            "defaultAudioLanguage": "en",
        },
        "status": {"privacyStatus": "private", "publishAt": publish_at_utc, "selfDeclaredMadeForKids": False}
    }
    boundary = "earnxs_upload_boundary_xyz"
    metadata_part = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
                      f"{json.dumps(metadata)}\r\n").encode('utf-8')
    with open(file_path, 'rb') as f:
        video_bytes = f.read()
    body = (metadata_part + f"--{boundary}\r\nContent-Type: video/mp4\r\n\r\n".encode('utf-8')
            + video_bytes + f"\r\n--{boundary}--".encode('utf-8'))
    headers = {
        'Authorization': f'Bearer {tok["access_token"]}',
        'Content-Type': f'multipart/related; boundary={boundary}',
        'Content-Length': str(len(body)),
    }
    resp = requests.post(
        'https://www.googleapis.com/upload/youtube/v3/videos?uploadType=multipart&part=snippet,status',
        headers=headers, data=body, timeout=120)
    return resp

def error_reason(resp):
    try:
        data = resp.json()
        errors = data.get('error', {}).get('errors') or []
        if errors:
            return ", ".join(sorted({e.get('reason', '?') for e in errors}))
        return data.get('error', {}).get('status', resp.text[:200])
    except Exception:
        return resp.text[:200]

def verify_recent_upload(tok, title, within_seconds=900):
    """After a network error during upload, check whether the video actually
    landed on the channel (it may have succeeded server-side even though we
    never saw the response). Returns a video id if found, else None."""
    try:
        resp = requests.get(
            'https://www.googleapis.com/youtube/v3/search',
            params={
                'part': 'snippet',
                'forMine': 'true',
                'type': 'video',
                'order': 'date',
                'maxResults': 5,
                'q': title,
            },
            headers={'Authorization': f'Bearer {tok["access_token"]}'},
            timeout=30,
        )
        if resp.status_code != 200:
            log(f"  (verify check failed: {resp.status_code} {resp.text[:200]})")
            return None
        items = resp.json().get('items', [])
        now = datetime.datetime.utcnow()
        for it in items:
            snip = it.get('snippet', {})
            if snip.get('title') != title:
                continue
            published = snip.get('publishTime') or snip.get('publishedAt')
            if not published:
                continue
            try:
                pub_dt = datetime.datetime.strptime(published, "%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                continue
            if (now - pub_dt).total_seconds() <= within_seconds:
                return it['id']['videoId']
        return None
    except requests.exceptions.RequestException as e:
        log(f"  (verify check itself failed: {e})")
        return None

SERIES_LINKS_PATH = os.path.join(HERE, 'series_links.json')
DESC_VERSION = 5  # bump when the description format changes; older uploads get updated automatically

def full_video_link(row):
    try:
        links = json.load(open(SERIES_LINKS_PATH))
    except (OSError, ValueError):
        links = {}
    return links.get(row['series'])

def build_description(row):
    link = full_video_link(row)
    link_line = f"Watch the full video: {link}\n\n" if link else "More from EarnXS: https://www.youtube.com/@EarnXS\n\n"
    return (f"{row['hook']} {row['lesson']} Tell me in the comments.\n"
            f"Follow EarnXS for short lessons on the habits and psychology of success.\n\n"
            f"{link_line}"
            f"More EarnXS:\n"
            f"Instagram: https://instagram.com/earnxshq\n"
            f"Facebook: https://facebook.com/earnxsmedia\n"
            f"Threads: https://www.threads.com/@earnxshq\n"
            f"TikTok: https://tiktok.com/@earnxs.hq\n"
            f"WhatsApp Channel: https://whatsapp.com/channel/0029VbEXsJJDzgTFOs2YCn07\n"
            f"LinkedIn: https://linkedin.com/in/aadilraokhan\n\n"
            f"{row['hashtag']} #EarnXS #Mindset #SuccessHabits #Shorts")

def sync_descriptions(tok, state, schedule, limit=20):
    """Update descriptions of already-uploaded Shorts that were made with an older format (50 quota units each)."""
    by_cap = {r['cap_row']: r for r in schedule}
    h = {'Authorization': 'Bearer ' + tok['access_token']}
    done = 0
    for cap, u in state['uploads'].items():
        if done >= limit:
            break
        if u.get('desc_version') == DESC_VERSION or not u.get('video_id') or int(cap) not in by_cap:
            continue
        j = requests.get('https://www.googleapis.com/youtube/v3/videos', params={'part': 'snippet', 'id': u['video_id']}, headers=h).json()
        if not j.get('items'):
            u['desc_version'] = DESC_VERSION  # deleted from channel; nothing to update
            continue
        sn = j['items'][0]['snippet']
        new_desc = build_description(by_cap[int(cap)])
        body = {'id': u['video_id'], 'snippet': {k: sn[k] for k in ('title', 'categoryId', 'tags', 'defaultLanguage', 'defaultAudioLanguage') if k in sn}}
        body['snippet']['description'] = new_desc
        resp = requests.put('https://www.googleapis.com/youtube/v3/videos', params={'part': 'snippet'}, headers={**h, 'Content-Type': 'application/json'}, json=body)
        if resp.status_code == 200:
            u['desc_version'] = DESC_VERSION; done += 1
            log(f"  Description updated for '{u['title']}' ({u['video_id']})")
        else:
            log(f"  Description update FAILED for '{u['title']}': {error_reason(resp)}")
            if resp.status_code in (403, 429):
                break
    save_state(state)

def local_to_utc(date_str, time_str):
    # Pakistan is UTC+5, no DST
    dt = datetime.datetime.fromisoformat(f"{date_str}T{time_str}")
    dt_utc = dt - datetime.timedelta(hours=5)
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

def load_state():
    with open(STATE_PATH) as f:
        state = json.load(f)
    state.setdefault('done_cap_rows', [])
    state.setdefault('uploads', {})  # cap_row (str) -> {video_id, title, published_at, file, uploaded_at}
    return state

def save_state(state):
    state['done_cap_rows'] = sorted(set(state['done_cap_rows']))
    with open(STATE_PATH, 'w') as f:
        json.dump(state, f, indent=2)

def extract_cover_frame(file_path):
    """Grab the designed opening-cover frame (face + hook text) as a JPEG, under 2MB."""
    import subprocess, tempfile
    fd, out_path = tempfile.mkstemp(suffix='.jpg')
    os.close(fd)
    # Preferred: the Short's own cover image in covers/ (some Shorts have no cover card in the video)
    try:
        stem = os.path.splitext(os.path.basename(file_path))[0]
        if stem.endswith('_YT'):
            stem = stem[:-3]
        r = requests.get(f"{VIDEO_BASE}/covers/{requests.utils.quote(stem)}.jpg", timeout=60)
        if r.status_code == 200 and len(r.content) > 10000:
            with open(out_path, 'wb') as fh:
                fh.write(r.content)
            return out_path
    except Exception as e:
        log(f"  (cover image download failed, using the video frame: {e})")
    try:
        subprocess.run(
            ['ffmpeg', '-y', '-ss', str(THUMB_FRAME_SECONDS), '-i', file_path,
             '-frames:v', '1', '-q:v', '3', out_path],
            check=True, capture_output=True, timeout=60)
        if os.path.getsize(out_path) > 2 * 1024 * 1024:
            # re-encode smaller if somehow oversized
            subprocess.run(
                ['ffmpeg', '-y', '-ss', str(THUMB_FRAME_SECONDS), '-i', file_path,
                 '-frames:v', '1', '-q:v', '8', out_path],
                check=True, capture_output=True, timeout=60)
        return out_path
    except Exception as e:
        log(f"  (frame extraction failed: {e})")
        try:
            os.remove(out_path)
        except OSError:
            pass
        return None

def set_thumbnail(tok, video_id, image_path):
    with open(image_path, 'rb') as f:
        image_bytes = f.read()
    resp = requests.post(
        f'https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={video_id}',
        headers={
            'Authorization': f'Bearer {tok["access_token"]}',
            'Content-Type': 'image/jpeg',
            'Content-Length': str(len(image_bytes)),
        },
        data=image_bytes, timeout=60)
    return resp

def get_processing_status(tok, video_ids):
    """Batch-check processing status for up to 50 video ids at once."""
    if not video_ids:
        return {}
    resp = requests.get(
        'https://www.googleapis.com/youtube/v3/videos',
        params={'part': 'processingDetails', 'id': ','.join(video_ids)},
        headers={'Authorization': f'Bearer {tok["access_token"]}'}, timeout=30)
    if resp.status_code != 200:
        log(f"  (processingDetails check failed: {error_reason(resp)})")
        return {}
    out = {}
    for item in resp.json().get('items', []):
        out[item['id']] = item.get('processingDetails', {}).get('processingStatus')
    return out

def process_pending_thumbnails(tok, state):
    """For any upload whose custom cover hasn't been set yet, set it now if the
    video has finished processing (required before thumbnails.set works reliably
    on Shorts); otherwise leave it for a later run to retry."""
    pending = [(cap_row, info) for cap_row, info in state['uploads'].items()
               if not info.get('thumbnail_set')]
    if not pending:
        return
    pending = pending[:THUMB_MAX_PENDING_PER_RUN]
    statuses = get_processing_status(tok, [info['video_id'] for _, info in pending])

    for cap_row, info in pending:
        vid = info['video_id']
        status = statuses.get(vid)
        if status != 'succeeded':
            log(f"  Thumbnail pending for '{info['title']}' ({vid}): processing status = {status!r}, will retry next run")
            continue

        try:
            file_path = fetch_video(info['file'])
        except Exception:
            file_path = ''
        if not os.path.exists(file_path):
            log(f"  Thumbnail SKIP for '{info['title']}' ({vid}): source file not found at {file_path}")
            continue

        frame_path = extract_cover_frame(file_path)
        if not frame_path:
            continue
        try:
            resp = set_thumbnail(tok, vid, frame_path)
        finally:
            try:
                os.remove(frame_path)
            except OSError:
                pass

        if resp.status_code == 200:
            log(f"  Thumbnail set for '{info['title']}' ({vid})")
            info['thumbnail_set'] = True
            save_state(state)
        else:
            log(f"  Thumbnail FAILED for '{info['title']}' ({vid}): {error_reason(resp)}")

STUCK_AFTER_HOURS = 2  # an upload still not processed after this long (with no file received) is treated as stuck

def find_stuck_uploads(tok, state):
    """Return [(cap_row, old_video_id)] for uploads YouTube never finished receiving
    (Studio shows 'Processing will begin shortly' forever). Marks healthy ones processed_ok so they're not rechecked."""
    now = datetime.datetime.utcnow()
    to_check = {}
    for cap, u in state['uploads'].items():
        if u.get('processed_ok') or not u.get('video_id') or not u.get('uploaded_at'):
            continue
        try:
            age_h = (now - datetime.datetime.strptime(u['uploaded_at'], "%Y-%m-%dT%H:%M:%SZ")).total_seconds() / 3600
        except ValueError:
            continue
        to_check[u['video_id']] = (cap, age_h)
    stuck = []
    ids = list(to_check)
    for i in range(0, len(ids), 50):
        resp = requests.get('https://www.googleapis.com/youtube/v3/videos',
                            params={'part': 'status,processingDetails,fileDetails', 'id': ','.join(ids[i:i+50])},
                            headers={'Authorization': 'Bearer ' + tok['access_token']})
        if resp.status_code != 200:
            log(f"  Stuck-check skipped: {error_reason(resp)}")
            return stuck
        for it in resp.json().get('items', []):
            cap, age_h = to_check[it['id']]
            pstat = it.get('processingDetails', {}).get('processingStatus')
            has_file = bool(it.get('fileDetails', {}).get('fileSize'))
            if pstat == 'succeeded':
                state['uploads'][cap]['processed_ok'] = True
            elif age_h >= STUCK_AFTER_HOURS and not has_file and pstat in ('processing', 'failed', None):
                log(f"  STUCK: cap_row={cap} '{state['uploads'][cap]['title']}' ({it['id']}) status={pstat}, no file after {age_h:.1f}h")
                stuck.append((int(cap), it['id']))
        # videos missing from the response were deleted on the channel -> leave them alone
    save_state(state)
    return stuck

def reupload_stuck(tok, row, old_vid, state):
    """Upload a fresh copy; only after success delete the broken copy. Returns new video id or None (or 'QUOTA')."""
    file_path, score = find_best_file(row['title'])
    if not file_path or score < 2:
        log(f"  Can't re-upload '{row['title']}': no confident file match"); return None
    title = safe_title(row['title']); publish_at = local_to_utc(row['date'], row['time'])
    if publish_at <= datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"):
        # original slot already passed (YouTube rejects a past publishAt): publish ~15 min from now instead
        publish_at = (datetime.datetime.utcnow() + datetime.timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    log(f"REUPLOAD cap_row={row['cap_row']} '{title}' (stuck {old_vid}) -> {publish_at}")
    try:
        resp = upload_video(tok, file_path, title, build_description(row), build_tags(row), publish_at)
    except requests.exceptions.RequestException as e:
        log(f"  REUPLOAD network error: {e} (will check again next run)"); return None
    if resp.status_code in (403, 429) and ('quota' in resp.text.lower() or 'exceeded' in resp.text.lower()):
        log(f"  QUOTA EXCEEDED during re-upload"); return 'QUOTA'
    if resp.status_code != 200:
        log(f"  REUPLOAD FAILED ({resp.status_code}): {error_reason(resp)}"); return None
    vid = resp.json()['id']
    log(f"  OK -> new video id {vid}")
    state['uploads'][str(row['cap_row'])] = {"video_id": vid, "title": row['title'], "published_at": publish_at,
        "file": os.path.basename(file_path),
        "uploaded_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "thumbnail_set": False, "replaced_stuck_video": old_vid}
    save_state(state)
    d = requests.delete('https://www.googleapis.com/youtube/v3/videos', params={'id': old_vid},
                        headers={'Authorization': 'Bearer ' + tok['access_token']})
    log(f"  Deleted stuck copy {old_vid}: HTTP {d.status_code}")
    return vid

def sync_publish_times(tok, state, schedule):
    """If a Short's date/time in schedule_full.json changed and it is still unpublished on YouTube,
    move its YouTube publish time to match."""
    now_utc = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    by_row = {str(r['cap_row']): r for r in schedule}
    changed = 0
    for cap_row, info in state['uploads'].items():
        row = by_row.get(cap_row)
        if not row or not info.get('video_id'):
            continue
        want = local_to_utc(row['date'], row['time'])
        have = info.get('published_at', '')
        if want == have or have <= now_utc or want <= now_utc:
            continue
        body = {"id": info['video_id'], "status": {"privacyStatus": "private", "publishAt": want,
                                                   "selfDeclaredMadeForKids": False}}
        r = requests.put('https://www.googleapis.com/youtube/v3/videos?part=status',
                         headers={'Authorization': f'Bearer {tok["access_token"]}', 'Content-Type': 'application/json'},
                         data=json.dumps(body))
        if r.status_code == 200:
            info['published_at'] = want; changed += 1
            log(f"  Moved '{info.get('title')}' to {row['date']} {row['time'][:5]} PKT")
        else:
            log(f"  Could not move '{info.get('title')}': {error_reason(r)}")
    if changed:
        log(f"Publish times updated for {changed} Shorts.")


def main():
    with open(SCHEDULE_PATH) as f:
        schedule = json.load(f)
    state = load_state()
    done = set(state['done_cap_rows'])

    pending = [r for r in schedule if r['cap_row'] not in done]
    pending.sort(key=lambda r: (r['date'], r['time']))

    if not pending:
        log("All 84 Shorts have been uploaded. Nothing to do.")
        return

    tok = json.loads(os.environ['YT_TOKEN_JSON'])
    try:
        tok = refresh_access_token(tok)
    except Exception as e:
        log(f"YOUTUBE LOGIN FAILED: Google refused the saved login ({e}). It needs reconnecting.")
        print("BATCH_STATUS: LOGIN_FAILED"); sys.exit(1)

    # Publish times of Shorts already uploaded are managed directly on YouTube (Dec 2026),
    # so they are never re-synced from schedule_full.json. sync_publish_times() is kept but not called.

    uploaded_this_run = 0
    uploaded_details = []  # [(cap_row, title, video_id)]
    stopped_early = False
    start_time = time.time()
    today = datetime.datetime.utcnow().strftime("%Y-%m-%d")
    uploaded_today = sum(1 for u in state['uploads'].values() if str(u.get('uploaded_at','')).startswith(today))
    allowed = max(0, MAX_PER_RUN - uploaded_today)
    out_of_time = False
    if allowed == 0:
        log(f"Daily cap reached ({uploaded_today} uploaded today UTC). No new uploads this call.")

    # Repair uploads that got stuck at "Processing will begin shortly" (connection cut mid-upload).
    # Each repair uses one of today's upload slots and runs before new uploads.
    log("Checking earlier uploads for stuck processing...")
    sched_by_cap = {r['cap_row']: r for r in schedule}
    for cap, old_vid in find_stuck_uploads(tok, state):
        if allowed <= 0 or time.time() - start_time > TIME_BUDGET_SECONDS:
            out_of_time = out_of_time or allowed > 0
            log(f"  Stuck cap_row={cap} left for next call (no slot/time left)")
            continue
        res = reupload_stuck(tok, sched_by_cap[cap], old_vid, state)
        if res == 'QUOTA':
            stopped_early = True; allowed = 0; break
        if res:
            allowed -= 1; uploaded_this_run += 1
            uploaded_details.append((cap, sched_by_cap[cap]['title'] + ' (re-upload of stuck video)', res))

    for row in (pending[:allowed] if not stopped_early else []):
        if time.time() - start_time > TIME_BUDGET_SECONDS:
            out_of_time = True
            log("Time budget reached for this call; remaining uploads continue on the next call.")
            break
        file_path, score = find_best_file(row['title'])
        if not file_path or score < 2:
            log(f"SKIP (no confident file match, score={score}): '{row['title']}' -> best guess: {file_path}")
            continue

        title = safe_title(row['title'])
        description = build_description(row)
        tags = build_tags(row)
        publish_at = local_to_utc(row['date'], row['time'])
        if publish_at < MIN_PUBLISH_UTC:
            log(f"SKIP cap_row={row['cap_row']} '{row['title']}': publish time {publish_at} is before {MIN_PUBLISH_UTC}")
            continue

        log(f"Uploading cap_row={row['cap_row']} '{title}' from {os.path.basename(file_path)} -> {publish_at} tags={tags}")

        try:
            resp = upload_video(tok, file_path, title, description, tags, publish_at)
        except requests.exceptions.RequestException as e:
            log(f"  NETWORK ERROR during upload: {e}")
            log(f"  Checking channel in case the upload actually went through before giving up...")
            vid = verify_recent_upload(tok, title)
            if vid:
                log(f"  CONFIRMED: '{title}' did upload despite the network error -> video id {vid}")
                done.add(row['cap_row'])
                state['uploads'][str(row['cap_row'])] = {
                    "video_id": vid,
                    "title": row['title'],
                    "published_at": publish_at,
                    "file": os.path.basename(file_path),
                    "uploaded_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "recovered_after_network_error": True,
                    "thumbnail_set": False,
                }
                uploaded_this_run += 1
                uploaded_details.append((row['cap_row'], row['title'], vid))
                state['done_cap_rows'] = sorted(done)
                save_state(state)
            else:
                log(f"  Not found on channel -- genuinely failed, leaving for next run (not marked done)")
            continue  # don't let one bad row kill the whole batch

        if resp.status_code == 200:
            vid = resp.json()['id']
            log(f"  OK -> video id {vid}")
            done.add(row['cap_row'])
            state['uploads'][str(row['cap_row'])] = {
                "video_id": vid,
                "title": row['title'],
                "published_at": publish_at,
                "file": os.path.basename(file_path),
                "uploaded_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
                "thumbnail_set": False,
                "desc_version": DESC_VERSION,
            }
            uploaded_this_run += 1
            uploaded_details.append((row['cap_row'], row['title'], vid))
            # save progress after every success so a later crash can't cause a re-upload
            state['done_cap_rows'] = sorted(done)
            save_state(state)
        elif resp.status_code in (403, 429) and ('quota' in resp.text.lower() or 'exceeded' in resp.text.lower()):
            log(f"  QUOTA EXCEEDED, stopping this run. Reason: {error_reason(resp)}")
            stopped_early = True
            break
        else:
            log(f"  FAILED ({resp.status_code}): {error_reason(resp)}")
            # don't mark as done; will retry next run

    state['done_cap_rows'] = sorted(done)
    save_state(state)

    if not out_of_time:
        log("Checking for any uploads still needing their custom thumbnail set...")
        # New uploads take a few minutes to process before YouTube accepts a thumbnail,
        # so wait for them here (up to ~12 min) instead of leaving them for a later run.
        for _ in range(25):
            process_pending_thumbnails(tok, state)
            if all(u.get('thumbnail_set') for u in state['uploads'].values()):
                break
            time.sleep(30)
        if time.time() - start_time < TIME_BUDGET_SECONDS:
            sync_descriptions(tok, state, schedule)

    remaining = len(schedule) - len(done)
    log(f"Run complete. Uploaded {uploaded_this_run} this run. {remaining} Shorts remain. stopped_early={stopped_early}")
    if uploaded_details:
        log("Summary of this run's uploads:")
        for cap_row, title, vid in uploaded_details:
            log(f"  - '{title}' -> https://studio.youtube.com/video/{vid}/edit")
    today_total = uploaded_today + uploaded_this_run
    if remaining == 0:
        status = "ALL_DONE"
    elif stopped_early:
        status = "QUOTA_EXCEEDED"
    elif out_of_time and today_total < MAX_PER_RUN:
        status = "MORE_TODAY"
    else:
        status = "DAILY_CAP_REACHED"
    print(f"BATCH_STATUS: {status} uploaded_today={today_total} remaining={remaining}")

def thumbs_only():
    """Hourly pass: set any custom covers still missing (no uploads)."""
    state = load_state()
    if all(u.get('thumbnail_set') for u in state['uploads'].values()):
        return
    tok = json.loads(os.environ['YT_TOKEN_JSON'])
    tok = refresh_access_token(tok)
    log("Hourly cover check...")
    process_pending_thumbnails(tok, state)
    save_state(state)


if __name__ == '__main__':
    thumbs_only() if (len(sys.argv) > 1 and sys.argv[1] == 'thumbs') else main()
