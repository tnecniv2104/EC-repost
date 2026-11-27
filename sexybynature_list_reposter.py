
import os
import time
from datetime import datetime, timedelta, timezone

from atproto import Client, models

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


def post_date(post):
    created = getattr(post.record, "created_at", None)

    if not created:
        created = post.indexed_at

    return datetime.fromisoformat(
        created.replace("Z", "+00:00")
    )


def is_recent(post, cutoff):
    try:
        return post_date(post) >= cutoff
    except (ValueError, AttributeError):
        return False


def is_original_media(feed_item):
    post = feed_item.post

    if getattr(feed_item, "reason", None):
        return False

    record = post.record

    if getattr(record, "reply", None):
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
            if not is_recent(feed_item.post, cutoff):
                reached_cutoff = True
                continue

            if is_original_media(feed_item):
                candidates.append(feed_item)

        if reached_cutoff or not response.cursor:
            break

        cursor = response.cursor

    # IMPORTANT: oldest first, newest last.
    candidates.sort(
        key=lambda item: post_date(item.post)
    )

    log(f"Scanned {pages} list-feed pages.")
    log(f"Eligible media posts: {len(candidates)}")

    if candidates:
        log(
            f"First: oldest post "
            f"{post_date(candidates[0].post).isoformat()}"
        )
        log(
            f"Last: newest post "
            f"{post_date(candidates[-1].post).isoformat()}"
        )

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

    log(
        f"Processing @{author} - "
        f"{post_date(post).isoformat()}"
    )

    if not already_reposted:
        client.repost(uri, cid)
        log("Repost successful.")

        time.sleep(DELAY_REPOST_TO_LIKE)

    else:
        log("Already reposted.")

    if not already_liked:
        client.like(uri, cid)
        log("Like successful.")

    else:
        log("Already liked.")


def main():
    if not PASSWORD:
        raise RuntimeError("Missing SBN_PASSWORD.")

    client = Client()
    client.login(HANDLE, PASSWORD)

    log(f"Logged in as {HANDLE}.")
    log(f"Lookback: {LOOKBACK_MINUTES} minutes.")

    candidates = get_candidates(client)

    if not candidates:
        log("No eligible media posts found.")
        return

    processed = 0
    errors = 0

    for index, feed_item in enumerate(candidates, 1):
        log(f"POST {index}/{len(candidates)}")

        try:
            process_post(client, feed_item)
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
