
import os
import time
from datetime import datetime, timedelta, timezone

from atproto import Client, models

# ============================================================
# SEXYBYNATURE - LIST REPOSTER
# Original media posts only
# Lookback: 90 minutes
# Repost -> wait 2 seconds -> Like
# ============================================================

HANDLE = "sexybynature.bsky.social"
PASSWORD = os.getenv("SBN_PASSWORD")

LIST_URI = (
    "at://did:plc:trpfcjeopui5pnlvw7pbzauk/"
    "app.bsky.graph.list/3n24z3ycuue23"
)

LOOKBACK_MINUTES = 90
DELAY_REPOST_TO_LIKE = 2
PAGE_SIZE = 100


def log(message):
    print(f"[SexyByNature List Reposter] {message}", flush=True)


def is_recent(post, cutoff):
    record = post.record
    created_at = getattr(record, "created_at", None)

    if not created_at:
        created_at = post.indexed_at

    try:
        timestamp = datetime.fromisoformat(
            created_at.replace("Z", "+00:00")
        )

        return timestamp >= cutoff

    except (ValueError, AttributeError):
        return False


def is_original_media(feed_item):
    post = feed_item.post

    # Exclude reposts appearing in the list feed.
    if getattr(feed_item, "reason", None):
        return False

    record = post.record

    # Exclude replies.
    if getattr(record, "reply", None):
        return False

    embed = getattr(post, "embed", None)

    # Accept direct image embeds.
    if isinstance(embed, models.AppBskyEmbedImages.View):
        return bool(embed.images)

    # Accept direct video embeds.
    if isinstance(embed, models.AppBskyEmbedVideo.View):
        return True

    # Exclude quotes, external links and text-only posts.
    return False


def get_candidates(client):
    cutoff = datetime.now(timezone.utc) - timedelta(
        minutes=LOOKBACK_MINUTES
    )

    candidates = []
    cursor = None
    pages = 0

    while True:
        params = models.AppBskyFeedGetListFeed.Params(
            list=LIST_URI,
            limit=PAGE_SIZE,
            cursor=cursor
        )

        response = client.app.bsky.feed.get_list_feed(params)
        pages += 1

        if not response.feed:
            break

        reached_cutoff = False

        for feed_item in response.feed:
            post = feed_item.post

            if not is_recent(post, cutoff):
                reached_cutoff = True
                continue

            if is_original_media(feed_item):
                candidates.append(feed_item)

        # Stop once older posts have been reached.
        if reached_cutoff or not response.cursor:
            break

        cursor = response.cursor

    log(f"Scanned {pages} list-feed pages.")
    log(f"Eligible original media posts: {len(candidates)}")

    return candidates


def process_post(client, feed_item):
    post = feed_item.post

    uri = post.uri
    cid = post.cid
    author = post.author.handle

    viewer = getattr(post, "viewer", None)

    already_reposted = bool(
        getattr(viewer, "repost", None)
    )

    already_liked = bool(
        getattr(viewer, "like", None)
    )

    log(f"Processing post from @{author}")

    if not already_reposted:
        client.repost(uri, cid)

        log("Repost successful.")

        # Exactly 2 seconds between repost and like.
        time.sleep(DELAY_REPOST_TO_LIKE)

    else:
        log("Already reposted. Skipping duplicate repost.")

    if not already_liked:
        client.like(uri, cid)
        log("Like successful.")

    else:
        log("Already liked. Skipping duplicate like.")


def main():
    if not PASSWORD:
        raise RuntimeError("Missing GitHub Secret SBN_PASSWORD.")

    client = Client()
    client.login(HANDLE, PASSWORD)

    log(f"Logged in as {HANDLE}.")
    log(f"Lookback: {LOOKBACK_MINUTES} minutes.")
    log(f"List: {LIST_URI}")

    candidates = get_candidates(client)

    if not candidates:
        log("No eligible media posts found.")
        return

    reposted = 0
    liked = 0
    errors = 0

    for feed_item in candidates:
        try:
            process_post(client, feed_item)
            reposted += 1

        except Exception as exc:
            errors += 1
            log(f"ERROR: {exc}")

    log("================================")
    log("SEXYBYNATURE LIST REPOSTER DONE")
    log(f"Processed: {reposted}")
    log(f"Errors: {errors}")
    log("================================")


if __name__ == "__main__":
    main()
