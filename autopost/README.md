EarnXS cloud AutoPost (see post.py)

- plan.csv decides what is posted, where and when (Pakistan time, 6-9 pm window).
- GitHub starts scheduled runs hours late. Any run within 12 hours of a slot stays awake, posts on the
  minute, saves after each post, and hands over to a new run before GitHub's 6-hour limit.
- TikTok, LinkedIn (Buffer) and Snapchat (bundle.social) are handed over up to 20 hours ahead.
- A post more than 90 minutes late, or failed 3 times, moves to the platform's next good slot (at most
  twice, then it is marked failed). Any failure turns the run red, so GitHub sends an email.
- youtube.yml wakes this workflow if no run is active.
- To run now: change run-request.txt with "[run]" in the commit message.
