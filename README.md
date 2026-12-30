# EarnXS Shorts

Posting copies of the EarnXS Shorts and the tool that publishes them automatically to
YouTube (youtube.com/@EarnXS), Facebook, Instagram, Threads, X (@earnxshq), TikTok (@earnxs.hq, through Buffer), LinkedIn and Snapchat Spotlight (through bundle.social).

Privacy policy: [PRIVACY.md](PRIVACY.md)

## How it works

| Platform | How | Times (Pakistan time) |
|---|---|---|
| YouTube | `.github/workflows/youtube.yml` uploads from `youtube/schedule_full.json` | 5:00 pm, 10:00 pm |
| X | `autopost/post.py` (pay-per-use X API, no links) | 9:00 pm |
| Threads | `autopost/post.py` | 8:45 pm |
| Instagram | `autopost/post.py` | Mon–Thu 8:00 pm; Fri–Sun 9:30 pm |
| Facebook | `autopost/post.py` | Mon–Thu 8:30 pm; Fri 9:30 pm; Sat 9:00 pm; Sun 8:30 pm |
| TikTok | `autopost/post.py` hands each Short to Buffer 3 hours early | 9:00 pm |
| LinkedIn (Adil Khan profile) | `autopost/post.py` hands each Short to Buffer 3 hours early | 7:30 pm |
| Snapchat | `autopost/post.py` submits Snapchat Public Profile Spotlights through bundle.social; provider status is checked before marking published | `autopost/plan.csv` |

- `.github/workflows/autopost.yml` runs every 5 minutes and posts whatever is due in `autopost/plan.csv`, using the captions in `autopost/captions.json`. Results go to `autopost/log.txt`.
- Buffer (TikTok and LinkedIn) and bundle.social (Snapchat Spotlight) entries remain `submitted` until the provider reports final publication. Failed or overdue provider states are logged and make the workflow fail visibly; provider-accepted posts are not falsely marked `posted`.
- Posting is on only while `autopost/LIVE` and `youtube/LIVE` exist. Delete a file to pause that part.
- Change `autopost/test-request.txt` to run a login test (nothing is published).
- Change `autopost/validate-request.txt` with `[validate]` in the commit message to run syntax, unit and schedule validation without publishing.
- Change `autopost/run-request.txt` with `[run]` in the commit message to run posting at once.
- Secrets (GitHub Settings → Secrets → Actions): `FB_PAGE_TOKEN`, `THREADS_TOKEN`, `STATE_KEY`, `YT_TOKEN_JSON`, `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_SECRET`, `BUFFER_API_KEY`, `BUNDLE_TEAM_ID`, `BUNDLE_SOCIAL_API_KEY`.
- A post that fails 3 submission attempts, or is confirmed failed/overdue by its provider, makes the workflow fail visibly so it can be investigated.
- To replace a corrected Short, upload the fixed file here with the same name.
