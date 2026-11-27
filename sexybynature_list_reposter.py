
import os
import time
from datetime import datetime, timedelta, timezone

from atproto import Client, models

# ============================================================
# SEXYBYNATURE - LIST UNREPOST / REPOST
# Oldest first, newest last
# Original photos and videos only
# Lookback: 90 minutes
# ============================================================

HANDLE = "sexybynature.bsky.social"
PASSWORD = os.getenv("SBN_PASSWORD")

LIST_URI = (
    "at://did:plc:trpfcjeopui5pnlvw7pbzauk/"
    "app.bsky.graph.list/3n24z3ycuue23"
)

LOOKBACK_MINUTES = 90
SLEEP_SECONDS = 2
PAGE_SIZE = 100


def log(message):
    print(f"[SexyByNature] {message}", flush=True)


def post_date(post):
    created = getattr(post.record, "created_at", None)

    if not created:
        created = post.indexed_at

    return datetime.fromisoformat(
        created.replace("Z", "+00:00")
    )


def is_original_media(item):
    post = item.post

    if getattr(item, "reason", None):
        return False

    if getattr(post.record, "reply", None):
        return False

    embed = getattr(post, "embed", None)

    if isinstance(embed, models.AppBskyEmbedImages.View):
        return bool(embed.images)

    if isinstance(embed, models.AppBskyEmbedVideo.View):
        return True

    return False


def get_candidates(client):
    cutoff = datetime.now(timezone.utc) - timedelta(
        minutes=LOOKBACK_MINUTES
    )

    candidates = []
    cursor = None

    while True:
        params = models.AppBskyFeedGetListFeed.Params(
            list=LIST_URI,
            limit=PAGE_SIZE,
            cursor=cursor
        )

        response = client.app.bsky.feed.get_list_feed(params)

        if not response.feed:
            break

        reached_cutoff = False

        for item in response.feed:
            try:
                created = post_date(item.post)
            except (ValueError, AttributeError):
                continue

            if created < cutoff:
                reached_cutoff = True
                continue

            if is_original_media(item):
                candidates.append(item)

        if reached_cutoff or not response.cursor:
            break

        cursor = response.cursor

    # Oldest first.
    candidates.sort(key=lambda item: post_date(item.post))

    log(f"Eligible media posts: {len(candidates)}")

    return candidates


def process_post(client, item):
    post = item.post

    uri = post.uri
    cid = post.cid
    author = post.author.handle

    viewer = getattr(post, "viewer", None)

    existing_repost = getattr(viewer, "repost", None)
    existing_like = getattr(viewer, "like", None)

    log(f"Processing @{author}")
    log(f"Published: {post_date(post).isoformat()}")

    # 1. UNREPOST
    if existing_repost:
        client.delete_repost(existing_repost)
        log("Existing repost removed.")

    else:
        log("No existing repost.")

    # 2. REPOST
    client.repost(uri, cid)
    log("Fresh repost successful.")

    # 3. WAIT 2 SECONDS
    time.sleep(SLEEP_SECONDS)

    # 4. LIKE
    if not existing_like:
        client.like(uri, cid)
        log("Like successful.")
    else:
        log("Already liked. Like retained.")


def main():
    if not PASSWORD:
        raise RuntimeError("Missing GitHub Secret SBN_PASSWORD.")

    client = Client()
    client.login(HANDLE, PASSWORD)

    log(f"Logged in: {HANDLE}")
    log(f"Lookback: {LOOKBACK_MINUTES} minutes")

    candidates = get_candidates(client)

    if not candidates:
        log("No eligible media posts.")
        return

    processed = 0
    errors = 0

    for index, item in enumerate(candidates, 1):
        log(f"POST {index}/{len(candidates)}")

        try:
            process_post(client, item)
            processed += 1

        except Exception as exc:
            errors += 1
            log(f"ERROR: {exc}")

    log("================================")
    log("SEXYBYNATURE LIST REPOSTER DONE")
    log(f"Processed: {processed}")
    log(f"Errors: {errors}")
    log("================================")


if __name__ == "__main__":
    main()
