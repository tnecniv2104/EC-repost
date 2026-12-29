import os
import json
import time
import random
from collections import defaultdict
from datetime import datetime, timezone, timedelta

from atproto import Client, models


# ============================================================
# EYESCANDY TOTAL REPOSTER
#
# Normal sources:
#   - RedFoxOfficial
#   - Repost Always (max 5 per author)
#   - Hashtag #eyescandy
#   - Promo Random
#   - Promo Last
#
# Own Posts:
#   - Latest 3 original photo/video posts
#   - Oldest to newest
#   - Remove existing repost, then repost again
#
# State:
#   - normal_reposts
#   - promo_random_used
#   - likes
# ============================================================

USERNAME = "eyescandy.bsky.social"
PASSWORD = os.getenv("EYESCANDY_PASSWORD")
STATE_FILE = os.getenv("STATE_FILE", "eyescandy_state.json")

MAX_ACTIONS = 100

REPOST_ALWAYS_MAX_PER_USER = 5

NORMAL_LOOKBACK_HOURS = 10
REPOST_ALWAYS_LOOKBACK_HOURS = 6

PROMO_MAX_AGE_HOURS = 12
PROMO_RANDOM_POOL = 25
PROMO_RANDOM_REUSE_HOURS = 24

OWN_REBOOST_COUNT = 3
SLEEP_SECONDS = 2


REDFOX_FEED = (
    "https://bsky.app/profile/did:plc:"
    "cxrt7ggxkamgzxa47cggtees/feed/aaaoirmgh53zw"
)

REPOST_ALWAYS_LIST = (
    "https://bsky.app/profile/did:plc:"
    "sp54ouue6fp2dlvn2cux54ka/lists/3mncvshsuhi2d"
)

PROMO_LAST_LIST = (
    "https://bsky.app/profile/did:plc:"
    "sp54ouue6fp2dlvn2cux54ka/lists/3mncvroe6aj24"
)

PROMO_RANDOM_LIST = (
    "https://bsky.app/profile/did:plc:"
    "sp54ouue6fp2dlvn2cux54ka/lists/3mncvr7dr3x2d"
)

HASHTAG_BLACKLIST_LIST = (
    "https://bsky.app/profile/did:plc:"
    "sp54ouue6fp2dlvn2cux54ka/lists/3mnianivya72q"
)

HASHTAGS = ["#eyescandy"]


# ============================================================
# GENERAL HELPERS
# ============================================================

def now_utc():
    return datetime.now(timezone.utc)


def parse_dt(value):
    if not value:
        return None

    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def load_state():
    default = {
        "normal_reposts": {},
        "promo_random_used": {},
        "likes": {},
    }

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}

    for key in default:
        if not isinstance(data.get(key), dict):
            data[key] = {}

    data.pop("repost_always_reboosted", None)
    data.pop("multibooster_seen", None)
    data.pop("own_reboosted", None)
    data.pop("own_last_new_uri", None)
    data.pop("promo_last_used", None)

    promo_used = data.get("promo_random_used", {})
    if promo_used and all(isinstance(v, dict) for v in promo_used.values()):
        flattened = {}
        for actor_posts in promo_used.values():
            flattened.update(actor_posts)
        data["promo_random_used"] = flattened

    return data


def save_state():
    temp_file = STATE_FILE + ".tmp"

    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(
            state,
            f,
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )

    os.replace(temp_file, STATE_FILE)


def get_attr(obj, path, default=None):
    cur = obj

    for name in path.split("."):
        if cur is None:
            return default
        cur = getattr(cur, name, None)

    return default if cur is None else cur


def post_datetime(post):
    return (
        parse_dt(get_attr(post, "record.created_at"))
        or parse_dt(get_attr(post, "indexed_at"))
    )


def is_reply(post):
    return get_attr(post, "record.reply") is not None


def embed_type(post):
    for embed in (
        get_attr(post, "record.embed"),
        get_attr(post, "embed"),
    ):
        if embed is None:
            continue

        blob = " ".join((
            embed.__class__.__name__.lower(),
            str(getattr(embed, "py_type", "") or "").lower(),
            str(getattr(embed, "$type", "") or "").lower(),
        ))

        if "record_with_media" in blob or "recordwithmedia" in blob:
            return "quote_media"
        if "images" in blob:
            return "images"
        if "video" in blob:
            return "video"
        if "external" in blob:
            return "external"
        if "record" in blob:
            return "quote"

    return "none"


def is_quote(post):
    return embed_type(post) in {"quote", "quote_media"}


def has_media(post):
    return embed_type(post) in {"images", "video"}


def is_repost_feed_item(item):
    reason = getattr(item, "reason", None)
    return (
        reason is not None
        and "repost" in reason.__class__.__name__.lower()
    )


def suitable(post, allow_reply=False):
    return (
        has_media(post)
        and not is_quote(post)
        and (allow_reply or not is_reply(post))
    )


def age_ok(post, hours):
    dt = post_datetime(post)
    return bool(dt and dt >= now_utc() - timedelta(hours=hours))


def list_uri(url):
    parts = url.rstrip("/").split("/")
    owner = parts[-3]
    rkey = parts[-1]

    did = (
        owner if owner.startswith("did:")
        else client.resolve_handle(owner).did
    )

    return f"at://{did}/app.bsky.graph.list/{rkey}"


def feed_uri(url):
    parts = url.rstrip("/").split("/")
    owner = parts[-3]
    rkey = parts[-1]

    did = (
        owner if owner.startswith("did:")
        else client.resolve_handle(owner).did
    )

    return f"at://{did}/app.bsky.feed.generator/{rkey}"


# ============================================================
# LISTS AND AUTHOR FEEDS
# ============================================================

def members_from_list(url, label="List"):
    out = []
    cursor = None
    uri = list_uri(url)

    print(f"[{label}] loading list")

    while True:
        try:
            res = client.app.bsky.graph.get_list({
                "list": uri,
                "limit": 100,
                "cursor": cursor,
            })

            out.extend(x.subject.did for x in res.items)
            cursor = res.cursor

            if not cursor:
                break

        except Exception as e:
            print(f"[{label}] list error: {e}")
            break

    out = list(dict.fromkeys(out))
    print(f"[{label}] accounts: {len(out)}")
    return out


def author_feed(actor, limit=100, label="AUTHOR"):
    try:
        res = client.app.bsky.feed.get_author_feed({
            "actor": actor,
            "limit": min(100, limit),
        })

        return [
            item.post
            for item in res.feed
            if not is_repost_feed_item(item)
        ]

    except Exception as e:
        print(f"[{label}] author feed error for {actor}: {e}")
        return []


# ============================================================
# LIKES
# ============================================================

def like_after_action(post, label):
    uri = post.uri

    if uri in state["likes"]:
        return

    try:
        client.like(uri, post.cid)
        state["likes"][uri] = now_utc().isoformat()
        save_state()
        print(f"LIKE [{label}]")
        time.sleep(0.5)

    except Exception as e:
        msg = str(e).lower()

        if "already" in msg or "duplicate" in msg:
            state["likes"][uri] = now_utc().isoformat()
            save_state()
        else:
            print(f"LIKE ERROR [{label}]: {e}")


# ============================================================
# NORMAL REPOST
# ============================================================

def repost(post, label, do_like=True):
    global actions

    if actions >= MAX_ACTIONS:
        return False

    uri = post.uri

    if uri in state["normal_reposts"]:
        return False

    try:
        client.repost(uri, post.cid)
        actions += 1

        state["normal_reposts"][uri] = now_utc().isoformat()
        save_state()

        print(f"REPOST [{label}]")

        if do_like:
            like_after_action(post, label)

        time.sleep(SLEEP_SECONDS)
        return True

    except Exception as e:
        print(f"REPOST ERROR [{label}]: {e}")
        return False


# ============================================================
# OWN POSTS
# Original working author-feed method
# ============================================================

def reboost_own_post(post):
    global actions

    if actions >= MAX_ACTIONS:
        return False

    uri, cid = post.uri, post.cid

    try:
        try:
            res = client.app.bsky.feed.get_posts({"uris": [uri]})

            if res.posts:
                viewer = res.posts[0].viewer
                repost_uri = (
                    getattr(viewer, "repost", None)
                    if viewer else None
                )

                if repost_uri:
                    client.delete_repost(uri)
                    time.sleep(SLEEP_SECONDS)

        except Exception as e:
            print(f"UNREPOST NOTE [Own Posts] {uri}: {e}")

        client.repost(uri, cid)
        actions += 1

        print(f"REBOOST [Own Posts] {uri}")
        time.sleep(SLEEP_SECONDS)
        return True

    except Exception as e:
        print(f"REBOOST ERROR [Own Posts] {uri}: {e}")
        return False


def process_own_posts():
    """Reboost the newest 3 own original media posts."""
    print("[OWN POSTS] ophalen via eigen author feed...")

    own_did = client.me.did

    try:
        result = client.get_author_feed(actor=own_did, limit=100)
    except Exception as e:
        print(f"OWN POSTS ERROR: {type(e).__name__}: {e}")
        return

    own_posts = []

    for item in result.feed:
        post = item.post
        record = post.record

        # Ignore repost feed items completely.
        if getattr(item, "reason", None) is not None:
            continue

        # Must really be EyesCandy's own post.
        if post.author.did != own_did:
            continue

        if not isinstance(record, models.AppBskyFeedPost.Record):
            continue

        # Original standalone posts only.
        if getattr(record, "reply", None) is not None:
            continue

        embed = getattr(record, "embed", None)

        # No quotes / record-with-media.
        if isinstance(
            embed,
            (
                models.AppBskyEmbedRecord.Main,
                models.AppBskyEmbedRecordWithMedia.Main,
            ),
        ):
            continue

        # Direct image/video posts only.
        if not isinstance(
            embed,
            (
                models.AppBskyEmbedImages.Main,
                models.AppBskyEmbedVideo.Main,
            ),
        ):
            continue

        own_posts.append(post)

        if len(own_posts) >= OWN_REBOOST_COUNT:
            break

    print(f"[OWN POSTS] {len(own_posts)} eigen originele mediapost(s) gevonden")

    if not own_posts:
        print("OWN POSTS SKIP: geen eigen originele mediapost gevonden")
        return

    # Oldest first, newest last.
    own_posts.reverse()
    print("[OWN POSTS] reboost laatste 3 oud -> nieuw; state wordt genegeerd")

    for post in own_posts:
        if actions >= MAX_ACTIONS:
            print("[OWN POSTS] MAX_ACTIONS reached")
            break

        reboost_own_post(post)


# ============================================================
# REDFOX
# ============================================================

def collect_redfox():
    candidates = []

    print("[REDFOX] collecting")

    try:
        res = client.app.bsky.feed.get_feed({
            "feed": feed_uri(REDFOX_FEED),
            "limit": 100,
        })

        for item in res.feed:
            if is_repost_feed_item(item):
                continue

            post = item.post

            if suitable(post) and age_ok(post, NORMAL_LOOKBACK_HOURS):
                candidates.append((post, "RedFoxOfficial"))

    except Exception as e:
        print(f"[REDFOX] error: {e}")

    print(f"[REDFOX] candidates: {len(candidates)}")
    return candidates


# ============================================================
# REPOST ALWAYS
# ============================================================

def collect_repost_always():
    candidates = []

    print("[REPOST ALWAYS] collecting")

    for actor in members_from_list(REPOST_ALWAYS_LIST, "REPOST ALWAYS"):
        for post in author_feed(actor, 100, "REPOST ALWAYS"):
            if suitable(post) and age_ok(
                post, REPOST_ALWAYS_LOOKBACK_HOURS
            ):
                candidates.append((post, "Repost Always"))

    print(f"[REPOST ALWAYS] candidates: {len(candidates)}")
    return candidates


# ============================================================
# HASHTAGS
# ============================================================

def search_hashtag(tag, limit=100):
    query = tag if tag.startswith("#") else f"#{tag}"

    try:
        res = client.app.bsky.feed.search_posts({
            "q": query,
            "limit": min(100, limit),
            "sort": "latest",
        })
        return list(res.posts)

    except Exception as e:
        print(f"[HASHTAG] search error {query}: {e}")
        return []


def collect_hashtags():
    active = [x.strip() for x in HASHTAGS if x and x.strip()]

    if not active:
        print("[HASHTAGS] no active hashtags")
        return []

    blacklist = set(members_from_list(
        HASHTAG_BLACKLIST_LIST,
        "HASHTAG BLACKLIST",
    ))

    candidates = []
    seen = set()

    for tag in active:
        for post in search_hashtag(tag, 100):
            if post.uri in seen:
                continue

            seen.add(post.uri)

            if post.author.did in blacklist:
                continue

            if suitable(post) and age_ok(post, NORMAL_LOOKBACK_HOURS):
                candidates.append((post, f"Hashtag {tag}"))

    print(f"[HASHTAGS] candidates: {len(candidates)}")
    return candidates


# ============================================================
# PROMO LAST
# ============================================================

def collect_promo_last():
    candidates = []

    print("[PROMO LAST] collecting")

    for actor in members_from_list(PROMO_LAST_LIST, "PROMO LAST"):
        eligible = [
            post
            for post in author_feed(actor, 20, "PROMO LAST")
            if suitable(post) and age_ok(post, PROMO_MAX_AGE_HOURS)
        ]

        if eligible:
            chosen = max(
                eligible,
                key=lambda p: post_datetime(p) or now_utc(),
            )
            candidates.append((chosen, "Promo Last"))

    print(f"[PROMO LAST] candidates: {len(candidates)}")
    return candidates


# ============================================================
# PROMO RANDOM
# ============================================================

def collect_promo_random():
    candidates = []

    print("[PROMO RANDOM] collecting")

    cutoff = now_utc() - timedelta(hours=PROMO_RANDOM_REUSE_HOURS)

    for actor in members_from_list(PROMO_RANDOM_LIST, "PROMO RANDOM"):
        eligible = [
            post
            for post in author_feed(actor, 60, "PROMO RANDOM")
            if suitable(post) and age_ok(post, PROMO_MAX_AGE_HOURS)
        ][:PROMO_RANDOM_POOL]

        if not eligible:
            continue

        fresh = [
            post for post in eligible
            if post.uri not in state["promo_random_used"]
        ]

        if fresh:
            chosen = random.choice(fresh)
        else:
            reusable = [
                post for post in eligible
                if (
                    parse_dt(state["promo_random_used"].get(post.uri))
                    or now_utc()
                ) <= cutoff
            ]

            if not reusable:
                continue

            chosen = random.choice(reusable)

        candidates.append((chosen, "Promo Random"))

    print(f"[PROMO RANDOM] candidates: {len(candidates)}")
    return candidates


# ============================================================
# MAIN
# ============================================================

if not PASSWORD:
    raise SystemExit("EYESCANDY_PASSWORD is missing")

client = Client()
client.login(USERNAME, PASSWORD)

state = load_state()
actions = 0

print("=" * 58)
print("EYESCANDY TOTAL REPOSTER")
print(f"TIME: {now_utc().isoformat()}")
print("=" * 58)

normal_candidates = []
normal_candidates.extend(collect_redfox())
normal_candidates.extend(collect_repost_always())
normal_candidates.extend(collect_hashtags())
normal_candidates.extend(collect_promo_random())
normal_candidates.extend(collect_promo_last())

unique = {}

for post, label in normal_candidates:
    unique.setdefault(post.uri, (post, label))

ordered = sorted(
    unique.values(),
    key=lambda x: post_datetime(x[0]) or now_utc(),
)

print(f"[NORMAL] unique candidates: {len(ordered)}")

repost_always_per_author = defaultdict(int)

successful = 0
skipped_state = 0
skipped_repost_always_limit = 0

for post, label in ordered:
    if actions >= MAX_ACTIONS:
        print("[NORMAL] MAX_ACTIONS reached")
        break

    if post.uri in state["normal_reposts"]:
        skipped_state += 1
        continue

    if (
        label == "Repost Always"
        and repost_always_per_author[post.author.did]
        >= REPOST_ALWAYS_MAX_PER_USER
    ):
        skipped_repost_always_limit += 1
        continue

    if repost(post, label, do_like=True):
        successful += 1

        if label == "Repost Always":
            repost_always_per_author[post.author.did] += 1

        if label == "Promo Random":
            state["promo_random_used"][post.uri] = now_utc().isoformat()
            save_state()

print(f"[NORMAL] successful reposts: {successful}")
print(f"[NORMAL] already in state: {skipped_state}")
print(
    "[REPOST ALWAYS] author-limit skips: "
    f"{skipped_repost_always_limit}"
)

process_own_posts()

save_state()

print("=" * 58)
print(f"DONE: {actions} repost actions")
print("=" * 58)