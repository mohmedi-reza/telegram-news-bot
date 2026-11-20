from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Iterable

import httpx
from bs4 import BeautifulSoup
from tenacity import retry, stop_after_attempt, wait_exponential

from src.models import NewsPost

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        # Telegram uses ISO-like timestamps, sometimes with Z
        if value.endswith("Z"):
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _clean_text(node) -> str:
    if node is None:
        return ""
    # Preserve line breaks from <br>
    for br in node.find_all("br"):
        br.replace_with("\n")
    text = node.get_text("\n", strip=True)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_image_url(msg) -> str | None:
    """Pull the first photo/video thumb URL from Telegram web preview CSS."""
    for selector in (
        "a.tgme_widget_message_photo_wrap",
        "a.tgme_widget_message_video_thumb",
        "i.tgme_widget_message_video_thumb",
        "div.tgme_widget_message_photo",
    ):
        node = msg.select_one(selector)
        if node is None:
            continue
        style = node.get("style") or ""
        m = re.search(r"background-image:\s*url\(['\"]?(https?://[^'\")]+)", style)
        if m:
            return m.group(1)
        # some layouts use <img>
        img = node.select_one("img")
        if img and img.get("src"):
            return img["src"]
    img = msg.select_one("img.tgme_widget_message_photo")
    if img and img.get("src"):
        return img["src"]
    return None


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=8))
def fetch_channel_html(handle: str, *, before: int | None = None) -> str:
    handle = handle.lstrip("@")
    url = f"https://t.me/s/{handle}"
    params = {"before": before} if before else None
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "fa,en;q=0.8"}
    with httpx.Client(timeout=30.0, follow_redirects=True, headers=headers) as client:
        resp = client.get(url, params=params)
        resp.raise_for_status()
        return resp.text


def parse_posts(html: str, *, source_id: str, handle: str) -> list[NewsPost]:
    soup = BeautifulSoup(html, "lxml")
    handle = handle.lstrip("@")
    posts: list[NewsPost] = []

    for wrap in soup.select("div.tgme_widget_message_wrap"):
        msg = wrap.select_one("div.tgme_widget_message")
        if msg is None:
            continue
        data_post = msg.get("data-post") or ""
        # data-post looks like "MILITARYTODAYIR/12345"
        m = re.search(r"/(\d+)$", data_post)
        if not m:
            continue
        post_id = int(m.group(1))

        text_node = msg.select_one("div.tgme_widget_message_text")
        text = _clean_text(text_node)
        image_url = _extract_image_url(msg)
        if not text and not image_url:
            continue
        if not text:
            text = "(پست رسانه‌ای بدون کپشن)"

        time_node = msg.select_one("a.tgme_widget_message_date time")
        published_at = _parse_datetime(time_node.get("datetime") if time_node else None)
        views_node = msg.select_one("span.tgme_widget_message_views")
        views = views_node.get_text(strip=True) if views_node else None

        posts.append(
            NewsPost(
                source_id=source_id,
                source_handle=handle,
                post_id=post_id,
                text=text,
                url=f"https://t.me/{handle}/{post_id}",
                published_at=published_at,
                views=views,
                image_url=image_url,
            )
        )

    # Newest first in page; return oldest→newest for processing order
    posts.sort(key=lambda p: p.post_id)
    return posts


def fetch_latest_posts(
    handle: str,
    *,
    source_id: str,
    pages: int = 1,
) -> list[NewsPost]:
    handle = handle.lstrip("@")
    all_posts: dict[int, NewsPost] = {}
    before: int | None = None

    for _ in range(max(1, pages)):
        html = fetch_channel_html(handle, before=before)
        batch = parse_posts(html, source_id=source_id, handle=handle)
        if not batch:
            break
        for post in batch:
            all_posts[post.post_id] = post
        before = min(p.post_id for p in batch)
        if len(batch) < 5:
            break

    return sorted(all_posts.values(), key=lambda p: p.post_id)


def iter_new_posts(
    posts: Iterable[NewsPost],
    *,
    is_seen,
) -> list[NewsPost]:
    return [p for p in posts if not is_seen(p.source_id, p.post_id)]
