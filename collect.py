"""Outlier collector: finds English educational long-form YouTube videos that got
5x+ their channel's usual views in the last 6 months, and saves them for the site.

Runs on GitHub Actions. Needs the env var YT_API_KEY.
Phase "fill": runs every day until the whole search list has been done once.
Two of every three searches look at the last 30 days (over and over, so new
uploads keep coming in); the third works back through the older months.
Phase "weekly": then runs once a week (Mondays), newest videos only, and
refreshes view counts.
"""
import json, os, re, statistics, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

API = "https://www.googleapis.com/youtube/v3/"
KEY = os.environ.get("YT_API_KEY", "")
ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "docs", "data", "outliers.json")
STATE = os.path.join(ROOT, "state", "state.json")
SEEDS = os.path.join(ROOT, "seeds.json")

MIN_SCORE = 5.0          # outlier threshold (views / channel median)
MIN_VIEWS = 5000         # ignore tiny videos
MIN_SECONDS = 181        # long-form only (Shorts can be up to 3 min)
MIN_BASELINE_VIDEOS = 5  # channel needs this many long videos to judge
MIN_MEDIAN = 300         # channel must normally get at least this many views
MIN_LIKE_RATE = 0.005    # likes/views; paid-ad videos get millions of views and almost no likes
MAX_AGE_DAYS = 183       # last 6 months
DAILY_BUDGET = 9000      # of the free 10,000 quota units/day
BACKFILL_EVERY = 3       # every 3rd search goes to older months, the rest to the last 30 days
CHANNEL_CACHE_DAYS = 14
# YouTube categories that are NOT educational: film, autos, music, pets, sports,
# travel, gaming, comedy, entertainment, news, shows, trailers
# Keyword-free sweeps inside these categories catch topics no search term covers.
SWEEP_CATS = {"27": "Education", "26": "How-to & Style", "28": "Science & Tech", "22": "People & Blogs"}
EXCLUDED_CATS = {"1", "2", "10", "15", "17", "19", "20", "23", "24", "25", "30", "43", "44"}

EXCLUDED_COUNTRIES = {"IN"}  # by the country the channel sets on YouTube, even if it speaks English
# Common romanised Hindi/Urdu words: two or more in a title means it isn't an English video.
HINGLISH = set("kaise kare karen karein kya hai hain nahi nahin aur ke ki ka mein aap apna apne bina sirf paise kamaye kamao wala wale kyun kyu yeh sabse jaldi hoga karo banaye banao sikhe seekhe".split())

units = 0


class QuotaDone(Exception):
    pass


def call(endpoint, cost, **params):
    global units
    if units + cost > DAILY_BUDGET:
        raise QuotaDone()
    params["key"] = KEY
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                units += cost
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            if e.code == 403 and "quota" in body.lower():
                raise QuotaDone()
            if e.code in (500, 503) and attempt < 2:
                time.sleep(3)
                continue
            print(f"API error {e.code} on {endpoint}: {body[:200]}", file=sys.stderr)
            units += cost
            return {}
        except Exception as e:  # network hiccup
            if attempt < 2:
                time.sleep(3)
                continue
            print(f"Network error on {endpoint}: {e}", file=sys.stderr)
            return {}


def iso_seconds(d):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 0
    dd, h, mi, s = (int(x or 0) for x in m.groups())
    return dd * 86400 + h * 3600 + mi * 60 + s


def looks_english(snip):
    title = snip.get("title", "")
    if re.search(r"[\u0900-\u0DFF]", title) or len(HINGLISH & set(re.findall(r"[a-z]+", title.lower()))) >= 2:
        return False
    lang = (snip.get("defaultAudioLanguage") or snip.get("defaultLanguage") or "").lower()
    if lang:
        return lang.startswith("en")
    letters = [c for c in title if c.isalpha()]
    return bool(letters) and sum(c.isascii() for c in letters) / len(letters) > 0.95


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, obj, compact=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(obj, f, separators=(",", ":") if compact else None, indent=None if compact else 1)


def video_details(ids):
    out = {}
    for i in range(0, len(ids), 50):
        r = call("videos", 1, part="snippet,statistics,contentDetails", id=",".join(ids[i:i + 50]), maxResults=50)
        for it in r.get("items", []):
            out[it["id"]] = it
    return out


def channel_baseline(cid, cache, now):
    c = cache.get(cid)
    if c and (now - datetime.fromisoformat(c["at"])).days < CHANNEL_CACHE_DAYS:
        return c
    r = call("channels", 1, part="contentDetails,snippet,statistics", id=cid)
    items = r.get("items", [])
    if not items:
        cache[cid] = {"at": now.isoformat(), "median": None}
        return cache[cid]
    ch = items[0]
    uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    pl = call("playlistItems", 1, part="contentDetails", playlistId=uploads, maxResults=50)
    vids = [x["contentDetails"]["videoId"] for x in pl.get("items", [])]
    det = video_details(vids) if vids else {}
    views = []
    for v in det.values():
        secs = iso_seconds(v["contentDetails"].get("duration"))
        published = datetime.fromisoformat(v["snippet"]["publishedAt"].replace("Z", "+00:00"))
        if secs >= MIN_SECONDS and (now - published).days >= 7 and "viewCount" in v.get("statistics", {}):
            views.append(int(v["statistics"]["viewCount"]))
    median = statistics.median(views) if len(views) >= MIN_BASELINE_VIDEOS else None
    cache[cid] = {
        "at": now.isoformat(),
        "median": median,
        "name": ch["snippet"]["title"],
        "country": ch["snippet"].get("country", ""),
        "subs": int(ch["statistics"].get("subscriberCount", 0) or 0),
        "uploads": det,  # used once for free extra catches, not saved
    }
    return cache[cid]


def is_excluded(country, snip):
    """Indian channels; if the channel hides its country, go by Indian-English audio."""
    if country in EXCLUDED_COUNTRIES:
        return True
    return not country and (snip.get("defaultAudioLanguage") or "").lower() == "en-in"


def clean_languages(db, cache):
    """Fill in missing channel countries, then drop excluded channels and non-English videos.
    Costs 1 unit per 50 channels or videos; each one is checked once."""
    need = [c for c in {o["cid"] for o in db.values()} | set(cache) if "country" not in cache.get(c, {})]
    for i in range(0, len(need), 50):
        r = call("channels", 1, part="snippet", id=",".join(need[i:i + 50]), maxResults=50)
        if "items" not in r:
            continue
        found = {it["id"]: it["snippet"].get("country", "") for it in r["items"]}
        for c in need[i:i + 50]:
            # not cached yet: keep the country only, so its usual views get measured again
            cache.setdefault(c, {"at": "2000-01-01T00:00:00+00:00", "median": None})["country"] = found.get(c, "")
    for k in [k for k, o in db.items() if cache.get(o["cid"], {}).get("country") in EXCLUDED_COUNTRIES]:
        del db[k]
    for vid, it in video_details([k for k, o in db.items() if "en" not in o]).items():
        if looks_english(it["snippet"]) and not is_excluded(cache[db[vid]["cid"]].get("country"), it["snippet"]):
            db[vid]["en"] = 1
        else:
            del db[vid]


def build_jobs(seeds, now):
    """Every (search, duration, month-window) combo, in a fixed order.
    A search is a keyword in a niche, or a keyword-free sweep of a category."""
    jobs = []
    for month in range(6):
        for dur in ("medium", "long"):
            for cat, name in SWEEP_CATS.items():
                jobs.append((name, "", dur, month, cat))
            for niche, queries in seeds.items():
                for q in queries:
                    jobs.append((niche, q, dur, month, None))
    return jobs


def consider(v, base, niche, q, cutoff, db):
    """Add a video to the database if it is a qualifying outlier. Returns True if added."""
    vid, sn, st = v["id"], v["snippet"], v.get("statistics", {})
    if vid in db or not base.get("median") or base["median"] < MIN_MEDIAN:
        return False
    if is_excluded(base.get("country"), sn):
        return False
    secs = iso_seconds(v["contentDetails"].get("duration"))
    views = int(st.get("viewCount", 0) or 0)
    pub = datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00"))
    if (secs < MIN_SECONDS or views < MIN_VIEWS or pub < cutoff
            or sn.get("categoryId") in EXCLUDED_CATS or not looks_english(sn)
            or sn.get("liveBroadcastContent") not in (None, "none")):
        return False
    likes = int(st.get("likeCount", 0) or 0)  # hidden likes count as 0 (ads usually hide them)
    if likes / views < MIN_LIKE_RATE:
        return False
    score = views / base["median"]
    if score < MIN_SCORE:
        return False
    db[vid] = {
        "id": vid, "t": sn["title"], "c": sn["channelTitle"], "cid": sn["channelId"],
        "v": views, "m": int(base["median"]), "s": round(score, 1),
        "subs": base.get("subs", 0), "d": sn["publishedAt"][:10],
        "dur": secs, "n": niche, "q": q, "l": likes, "en": 1,
    }
    return True


def quota_day(t):
    """YouTube's free quota resets at midnight Pacific time."""
    return t.astimezone(ZoneInfo("America/Los_Angeles")).date()


def auto_due(state, now):
    """GitHub starts scheduled runs hours late, so several are booked per day.
    Only the first one of each quota day collects; the rest stop here."""
    last = state.get("last_auto")
    return not last or quota_day(datetime.fromisoformat(last)) != quota_day(now)


def run(force=False, auto=False):
    now = datetime.now(timezone.utc)
    state = load(STATE, {})
    state.setdefault("started", now.isoformat())
    state.setdefault("phase", "fill")
    state.setdefault("pointer", 0)
    state.setdefault("fresh_pointer", 0)
    state.setdefault("channels", {})
    db = {o["id"]: o for o in load(DATA, {"videos": []}).get("videos", [])}

    seeds = load(SEEDS, {})
    jobs = build_jobs(seeds, now)
    fresh_jobs = [j for j in jobs if j[3] == 0]  # last 30 days
    if state["phase"] == "fill" and state["pointer"] >= len(jobs):
        state["phase"] = "weekly"
    if state["phase"] == "weekly" and now.weekday() != 0 and not force:
        print("Weekly phase: today is not Monday, nothing to do.")
        return

    cutoff = now - timedelta(days=MAX_AGE_DAYS)
    added = 0
    bonus = 0
    searches = 0
    older_searches = 0

    try:
        clean_languages(db, state["channels"])

        # One-time clean-up of entries saved before the ad/low-quality filters existed.
        old = [k for k, o in db.items() if "l" not in o]
        if old:
            fresh = video_details(old)
            for k in old:
                it = fresh.get(k)
                o = db[k]
                likes = int(it["statistics"].get("likeCount", 0) or 0) if it else 0
                views = int(it["statistics"].get("viewCount", o["v"])) if it else o["v"]
                if not it or o["m"] < MIN_MEDIAN or likes / max(views, 1) < MIN_LIKE_RATE:
                    del db[k]
                else:
                    o["l"], o["v"] = likes, views
                    o["s"] = round(views / o["m"], 1)

        # Weekly phase: refresh views of what we already have (cheap: 1 unit per 50).
        if state["phase"] == "weekly" and db:
            fresh = video_details(list(db))
            for vid, it in fresh.items():
                o = db[vid]
                o["v"] = int(it["statistics"].get("viewCount", o["v"]))
                o["l"] = int(it["statistics"].get("likeCount", o.get("l", 0)) or 0)
                if o.get("m"):
                    o["s"] = round(o["v"] / o["m"], 1)

        while True:
            older = searches % BACKFILL_EVERY == BACKFILL_EVERY - 1 and state["pointer"] < len(jobs)
            if older:
                niche, q, dur, month, cat = jobs[state["pointer"]]
            else:
                niche, q, dur, month, cat = fresh_jobs[state["fresh_pointer"] % len(fresh_jobs)]
            win_end = now - timedelta(days=30 * month)
            win_start = now - timedelta(days=30 * (month + 1))
            params = dict(part="snippet", type="video", maxResults=50, videoDuration=dur,
                          relevanceLanguage="en", order="viewCount",
                          publishedAfter=win_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                          publishedBefore=win_end.strftime("%Y-%m-%dT%H:%M:%SZ"))
            if q:
                params["q"] = q
            if cat:
                params["videoCategoryId"] = cat
                params["regionCode"] = "US"
            r = call("search", 100, **params)
            state["pointer" if older else "fresh_pointer"] += 1
            searches += 1
            older_searches += older
            ids = [it["id"]["videoId"] for it in r.get("items", []) if it.get("id", {}).get("videoId")]
            ids = [i for i in ids if i not in db]
            if not ids:
                continue
            det = video_details(ids)
            for vid, v in det.items():
                sn = v["snippet"]
                if sn.get("categoryId") in EXCLUDED_CATS or not looks_english(sn):
                    continue
                base = channel_baseline(sn["channelId"], state["channels"], now)
                if consider(v, base, niche, q, cutoff, db):
                    added += 1
                # Free extra catches: other hits in this channel's recent uploads.
                uploads = base.pop("uploads", None)
                if uploads:
                    for u in uploads.values():
                        if consider(u, base, niche, "channel scan", cutoff, db):
                            added += 1
                            bonus += 1
    except QuotaDone:
        pass

    # Drop videos older than 6 months and old channel cache entries.
    db = {k: o for k, o in db.items() if o["d"] >= cutoff.strftime("%Y-%m-%d")}
    state["channels"] = {k: c for k, c in state["channels"].items()
                         if (now - datetime.fromisoformat(c["at"])).days < 60}
    state["last_run"] = {"at": now.isoformat(), "added": added, "from_channel_scans": bonus, "searches": searches, "older_searches": older_searches, "units": units,
                         "phase": state["phase"], "total": len(db)}
    if auto and searches:  # quota already used up = not counted, a later run tries again
        state["last_auto"] = now.isoformat()
    videos = sorted(db.values(), key=lambda o: -o["s"])
    save(DATA, {"updated": now.isoformat(), "phase": state["phase"], "count": len(videos), "videos": videos}, compact=True)
    save(STATE, state)
    print(json.dumps(state["last_run"]))


if __name__ == "__main__":
    if "--due" in sys.argv:
        print("run=" + ("yes" if auto_due(load(STATE, {}), datetime.now(timezone.utc)) else "no"))
        sys.exit()
    if not KEY:
        sys.exit("Missing YT_API_KEY")
    run(force="--force" in sys.argv, auto="--auto" in sys.argv)
