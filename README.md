# EarnXS Shorts

Posting copies of the EarnXS Shorts and the tool that publishes them automatically to
YouTube (youtube.com/@EarnXS), Facebook, Instagram, Threads and X (@earnxshq), and TikTok (@earnxs.hq, through Buffer).

Privacy policy: [PRIVACY.md](PRIVACY.md)

## How it works

| Platform | How | Times (Pakistan time) |
|---|---|---|
| YouTube | `.github/workflows/youtube.yml` uploads from `youtube/schedule_full.json` | 5:00 pm, 10:00 pm |
| X | `autopost/post.py` (pay-per-use X API, no links) | 11:00 am, 9:00 pm |
| Threads | `autopost/post.py` | 12:15 pm, 8:45 pm |
| Instagram | `autopost/post.py` | Mon–Thu 1:00 pm, 8:00 pm; Fri 3:00 pm, 9:30 pm; Sat–Sun 2:00 pm, 9:30 pm |
| Facebook | `autopost/post.py` | Mon–Thu 1:00 pm, 8:30 pm; Fri 3:00 pm, 9:30 pm; Sat 1:00 pm, 9:00 pm; Sun 12:00 pm, 8:30 pm |
| TikTok | `autopost/post.py` hands each Short to Buffer 3 hours early | 3:00 pm, 9:00 pm |
| LinkedIn (Adil Khan profile) | `autopost/post.py` hands each Short to Buffer 3 hours early | 3:00 pm, 7:30 pm |
| Snapchat | posted by hand at profile.snapchat.com (no free API) | each day's 3 together, evening |

- `.github/workflows/autopost.yml` runs every 10 minutes and posts whatever is due in `autopost/plan.csv`, using the captions in `autopost/captions.json`. Results go to `autopost/log.txt`.
- Posting is on only while `autopost/LIVE` and `youtube/LIVE` exist. Delete a file to pause that part.
- Change `autopost/test-request.txt` to run a login test (nothing is published).
- Change `autopost/run-request.txt` with `[run]` in the commit message to run posting at once.
- Secrets (GitHub Settings → Secrets → Actions): `FB_PAGE_TOKEN`, `THREADS_TOKEN`, `STATE_KEY`, `YT_TOKEN_JSON`, `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_SECRET`, `BUFFER_API_KEY`.
- A post that fails 3 times stops the run with an error, so GitHub emails earnxshq@gmail.com.
- To replace a corrected Short, upload the fixed file here with the same name.
