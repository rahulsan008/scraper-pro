from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests import Session


BASE_URL = "https://www.producthunt.com"
DEFAULT_YEAR = 2026
DEFAULT_MONTH = 4
DEFAULT_DAY = 15
DEFAULT_LIST_URL = f"{BASE_URL}/leaderboard/daily/{DEFAULT_YEAR}/{DEFAULT_MONTH}/{DEFAULT_DAY}"
DEFAULT_OUTPUT = "producthunt.json"
DEFAULT_TIMEOUT = 30
DEFAULT_DELAY_SECONDS = 0.5
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/135.0.0.0 Safari/537.36"
)


@dataclass
class LeaderboardEntry:
    post_id: str | None
    rank: int | None
    name: str | None
    short_description: str | None
    upvotes: int | None
    product_path: str | None
    product_url: str | None
    thumbnail_url: str | None


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", value).strip()
    return text or None


def text_of(node: Any) -> str | None:
    if node is None:
        return None
    return clean_text(node.get_text(" ", strip=True))


def attr_of(node: Any, attr: str) -> str | None:
    if node is None:
        return None
    return clean_text(node.get(attr))


def absolute_url(url: str | None) -> str | None:
    if not url:
        return None
    return urljoin(BASE_URL, url)


def parse_count(value: str | None) -> int | None:
    if not value:
        return None
    text = value.replace(",", "").strip().lower()
    match = re.search(r"(\d+(?:\.\d+)?)\s*([km]?)", text)
    if not match:
        digits = re.sub(r"[^\d]", "", text)
        return int(digits) if digits else None
    number = float(match.group(1))
    suffix = match.group(2)
    if suffix == "k":
        number *= 1_000
    elif suffix == "m":
        number *= 1_000_000
    return int(number)


def split_ranked_name(value: str | None) -> tuple[int | None, str | None]:
    text = clean_text(value)
    if not text:
        return None, None
    match = re.match(r"(?:(\d+)\.\s+)?(.+)", text)
    if not match:
        return None, text
    rank = int(match.group(1)) if match.group(1) else None
    name = clean_text(match.group(2))
    return rank, name


def make_session(use_cloudscraper: bool) -> Session:
    if use_cloudscraper:
        try:
            import cloudscraper  # type: ignore
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "cloudscraper is not installed. Install it or run without --use-cloudscraper."
            ) from exc
        session = cloudscraper.create_scraper()
    else:
        session = requests.Session()

    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": BASE_URL,
        }
    )
    return session


def fetch_html(session: Session, url: str, timeout: int) -> BeautifulSoup:
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser")


def fetch_html_text(session: Session, url: str, timeout: int) -> tuple[BeautifulSoup, str]:
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser"), response.text


def load_html_file(path: str | Path) -> BeautifulSoup:
    return BeautifulSoup(Path(path).read_text(encoding="utf-8"), "html.parser")


def load_html_text_file(path: str | Path) -> tuple[BeautifulSoup, str]:
    html = Path(path).read_text(encoding="utf-8")
    return BeautifulSoup(html, "html.parser"), html


def extract_post_id(section: Any) -> str | None:
    value = attr_of(section, "data-test")
    if not value:
        return None
    match = re.search(r"post-item-(\d+)", value)
    return match.group(1) if match else None


def parse_leaderboard_entry(section: Any) -> LeaderboardEntry:
    name_node = section.select_one("[data-test^='post-name-'] a[href]")
    image_node = section.select_one("img[src]")
    short_node = None

    for span in section.select("span"):
        text = text_of(span)
        if not text:
            continue
        if name_node and span.find("a") is name_node:
            continue
        if text.startswith("Promoted"):
            continue
        if len(text) > 8:
            short_node = span
            break

    rank, name = split_ranked_name(text_of(name_node))
    product_path = attr_of(name_node, "href")
    vote_node = section.select_one("[data-test='vote-button'] p")

    return LeaderboardEntry(
        post_id=extract_post_id(section),
        rank=rank,
        name=name,
        short_description=text_of(short_node),
        upvotes=parse_count(text_of(vote_node)),
        product_path=product_path,
        product_url=absolute_url(product_path),
        thumbnail_url=attr_of(image_node, "src"),
    )


def extract_balanced_json(text: str, start_index: int) -> str | None:
    if start_index < 0 or start_index >= len(text):
        return None
    opening = text[start_index]
    closing = "}" if opening == "{" else "]" if opening == "[" else None
    if closing is None:
        return None

    depth = 0
    in_string = False
    escaped = False

    for index in range(start_index, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
            continue
        if char == opening:
            depth += 1
            continue
        if char == closing:
            depth -= 1
            if depth == 0:
                return text[start_index:index + 1]

    return None


def extract_json_after_marker(text: str, marker: str) -> Any:
    marker_index = text.find(marker)
    if marker_index == -1:
        return None
    start_index = marker_index + len(marker)
    while start_index < len(text) and text[start_index].isspace():
        start_index += 1
    if start_index >= len(text) or text[start_index] not in "{[":
        return None
    json_text = extract_balanced_json(text, start_index)
    if not json_text:
        return None
    try:
        return json.loads(json_text)
    except json.JSONDecodeError:
        return None


def thumbnail_url_from_uuid(image_uuid: str | None, size: int = 96) -> str | None:
    if not image_uuid:
        return None
    return (
        f"https://ph-files.imgix.net/{image_uuid}"
        f"?auto=compress&codec=mozjpeg&cs=strip&auto=format&w={size}&h={size}&fit=crop&frame=1"
    )


def parse_leaderboard_from_embedded_data(html_text: str, limit: int | None) -> list[dict[str, Any]]:
    homefeed = extract_json_after_marker(html_text, '"homefeedItems":')
    if not isinstance(homefeed, dict):
        return []

    products: list[dict[str, Any]] = []
    for edge in homefeed.get("edges", []):
        node = edge.get("node") or {}
        if node.get("__typename") != "Post":
            continue

        product = node.get("product") or {}
        topics = node.get("topics") or {}
        topic_edges = topics.get("edges") or []
        tags = [
            topic.get("node", {}).get("name")
            for topic in topic_edges
            if topic.get("node", {}).get("name")
        ]

        products.append(
            {
                "post_id": clean_text(str(node.get("id"))) if node.get("id") is not None else None,
                "rank": parse_count(node.get("dailyRank")),
                "name": clean_text(node.get("name")),
                "short_description": clean_text(node.get("tagline")),
                "upvotes": node.get("latestScore"),
                "product_path": f"/products/{product.get('slug')}" if product.get("slug") else None,
                "product_url": absolute_url(f"/products/{product.get('slug')}") if product.get("slug") else None,
                "thumbnail_url": thumbnail_url_from_uuid(node.get("thumbnailImageUuid")),
                "launch_tags": tags,
                "comments_count": node.get("commentsCount"),
            }
        )

        if limit is not None and len(products) >= limit:
            break

    return products


def parse_leaderboard_page(soup: BeautifulSoup, html_text: str, limit: int | None) -> list[dict[str, Any]]:
    embedded_entries = parse_leaderboard_from_embedded_data(html_text, limit)
    if embedded_entries:
        return embedded_entries

    entries: list[dict[str, Any]] = []
    for section in soup.select("section[data-test^='post-item-']"):
        entries.append(asdict(parse_leaderboard_entry(section)))
        if limit is not None and len(entries) >= limit:
            break
    return entries


def dedupe_preserve_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def pick_first_external_link(soup: BeautifulSoup) -> str | None:
    for link in soup.select("a[href]"):
        href = attr_of(link, "href")
        if not href:
            continue
        text = (text_of(link) or "").lower()
        if "visit website" in text:
            return href
        if href.startswith("http") and "producthunt.com" not in href:
            return href
    return None


def extract_tags(soup: BeautifulSoup) -> list[str]:
    visit_button = soup.select_one("a[data-test='visit-website-button']")
    if visit_button is not None:
        tags_near_button: list[str] = []
        for link in visit_button.find_all_next("a", href=re.compile(r"^/categories/"), limit=3):
            label = text_of(link)
            if not label:
                continue
            tags_near_button.append(label)
        deduped = dedupe_preserve_order(tags_near_button)
        if deduped:
            return deduped

    tags: list[str] = []
    for link in soup.select("a[href^='/categories/']"):
        label = text_of(link)
        if not label:
            continue
        tags.append(label)
        if len(dedupe_preserve_order(tags)) >= 5:
            break
    return dedupe_preserve_order(tags)


def looks_like_description(text: str) -> bool:
    lowered = text.lower()
    if len(text) < 120 or len(text) > 2000:
        return False
    blocked = [
        "launch tags:",
        "company info",
        "follow ",
        "add to collection",
        "launch team / built with",
        "similar products",
        "top product categories",
        "trending categories",
        "top reviewed",
        "view all",
        "reviews",
        "followers",
        "upvote",
        "day rank",
        "launched in ",
    ]
    return not any(token in lowered for token in blocked)


def extract_long_description(soup: BeautifulSoup) -> str | None:
    main = soup.select_one("main") or soup.body
    if main is None:
        return None

    seen: set[str] = set()
    for node in main.select("p, span, div"):
        text = text_of(node)
        if not text or text in seen:
            continue
        seen.add(text)
        if looks_like_description(text):
            return text
    return None


def extract_tagline(soup: BeautifulSoup) -> str | None:
    for node in soup.select("h2"):
        text = text_of(node)
        if not text:
            continue
        if len(text) >= 8:
            return text
    return None


def sibling_text_value(node: Any) -> str | None:
    if node is None:
        return None
    if hasattr(node, "get_text"):
        return clean_text(node.get_text(" ", strip=True))
    return clean_text(str(node))


def looks_like_launch_summary(text: str) -> bool:
    lowered = text.lower()
    blocked = [
        "launching today",
        "launch tags:",
        "upvote",
        "day rank",
        "follow ",
        "add to collection",
        "share",
        "analytics",
        "free",
        "visit",
    ]
    if len(text) < 20:
        return False
    return not any(token == lowered or token in lowered for token in blocked)


def parse_product_page(
    soup: BeautifulSoup,
    html_text: str,
    product_url: str,
    expected_launch_name: str | None,
) -> dict[str, Any]:
    title = text_of(soup.select_one("h1"))
    tagline = extract_tagline(soup)
    website_url = attr_of(soup.select_one("a[data-test='visit-website-button'][href]"), "href") or pick_first_external_link(soup)
    tags = extract_tags(soup)
    description_meta = soup.select_one("meta[name='description']")
    long_description = attr_of(description_meta, "content") or extract_long_description(soup)
    latest_launch = extract_json_after_marker(html_text, '"latestLaunch":')

    if isinstance(latest_launch, dict):
        title = title or clean_text(((latest_launch.get("product") or {}).get("name")))
        tagline = tagline or clean_text(((latest_launch.get("product") or {}).get("tagline")))
        long_description = long_description or clean_text((latest_launch.get("product") or {}).get("description"))
        website_url = (
            website_url
            or clean_text(((latest_launch.get("primaryLink") or {}).get("url")))
            or clean_text(((latest_launch.get("product") or {}).get("websiteUrl")))
        )

    launch_heading = None
    launch_short_description = None
    if isinstance(latest_launch, dict):
        launch_heading = clean_text(latest_launch.get("name"))
        launch_short_description = clean_text(latest_launch.get("tagline"))

    if expected_launch_name:
        for heading in soup.select("h1, h2, h3"):
            heading_text = text_of(heading)
            if heading_text == expected_launch_name:
                launch_heading = heading_text
                for sibling in heading.next_siblings:
                    sibling_text = sibling_text_value(sibling)
                    if not sibling_text:
                        continue
                    if sibling_text.lower().startswith("launch tags:"):
                        break
                    if looks_like_launch_summary(sibling_text):
                        launch_short_description = sibling_text
                        break
                break

    return {
        "product_url": product_url,
        "product_name": title,
        "product_tagline": tagline,
        "website_url": website_url,
        "tags": tags,
        "long_description": long_description,
        "matched_launch_name": launch_heading,
        "matched_launch_short_description": launch_short_description,
    }


def enrich_entries(
    session: Session,
    entries: list[dict[str, Any]],
    timeout: int,
    delay_seconds: float,
    detail_html_dir: str | None,
) -> list[dict[str, Any]]:
    detail_dir = Path(detail_html_dir) if detail_html_dir else None
    enriched: list[dict[str, Any]] = []

    for entry in entries:
        product_url = entry.get("product_url")
        detail = None
        detail_error = None

        if product_url:
            try:
                soup = None
                if detail_dir:
                    slug = product_url.rstrip("/").split("/")[-1]
                    detail_path = detail_dir / f"{slug}.html"
                    if detail_path.exists():
                        soup, html_text = load_html_text_file(detail_path)
                    else:
                        html_text = None
                if soup is None:
                    soup, html_text = fetch_html_text(session, product_url, timeout)
                detail = parse_product_page(
                    soup=soup,
                    html_text=html_text or "",
                    product_url=product_url,
                    expected_launch_name=entry.get("name"),
                )
            except Exception as exc:  # pragma: no cover
                detail_error = str(exc)

        enriched.append(
            {
                **entry,
                "long_description": detail.get("long_description") if detail else None,
                "website_url": detail.get("website_url") if detail else None,
                "tags": detail.get("tags") if detail else [],
                "product_name": detail.get("product_name") if detail else None,
                "product_tagline": detail.get("product_tagline") if detail else None,
                "matched_launch_name": detail.get("matched_launch_name") if detail else None,
                "matched_launch_short_description": detail.get("matched_launch_short_description") if detail else None,
                "detail_error": detail_error,
            }
        )

        if delay_seconds > 0:
            time.sleep(delay_seconds)

    return enriched


def build_url(year: int, month: int, day: int) -> str:
    return f"{BASE_URL}/leaderboard/daily/{year}/{month}/{day}"


def write_json_file(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    output = json.dumps(payload, indent=2, ensure_ascii=False)
    path.write_text(f"{output}\n", encoding="utf-8")


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape Product Hunt daily leaderboard items into JSON."
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_LIST_URL,
        help=f"Leaderboard URL to scrape. Default: {DEFAULT_LIST_URL}",
    )
    parser.add_argument("--year", type=int, help="Leaderboard year. Overrides --url when combined with --month and --day.")
    parser.add_argument("--month", type=int, help="Leaderboard month. Overrides --url when combined with --year and --day.")
    parser.add_argument("--day", type=int, help="Leaderboard day. Overrides --url when combined with --year and --month.")
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum number of products to save. Examples: 1, 3, 5, 10, 15. Default: 10",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT,
        help=f"HTTP timeout in seconds. Default: {DEFAULT_TIMEOUT}",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_DELAY_SECONDS,
        help=f"Delay between requests in seconds. Default: {DEFAULT_DELAY_SECONDS}",
    )
    parser.add_argument(
        "--use-cloudscraper",
        action="store_true",
        help="Use cloudscraper instead of requests for bot-protected pages.",
    )
    parser.add_argument(
        "--skip-details",
        action="store_true",
        help="Only scrape the leaderboard page and skip product-page enrichment.",
    )
    parser.add_argument(
        "--list-html",
        help="Parse a saved leaderboard HTML file instead of fetching the leaderboard URL.",
    )
    parser.add_argument(
        "--detail-html-dir",
        help="Directory of saved product-page HTML files named '<slug>.html'.",
    )
    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT,
        help=f"Output JSON file path. Default: {DEFAULT_OUTPUT}",
    )
    return parser


def main() -> int:
    parser = build_argument_parser()
    args = parser.parse_args()

    if any(value is not None for value in (args.year, args.month, args.day)):
        if None in (args.year, args.month, args.day):
            parser.exit(status=2, message="Provide --year, --month, and --day together.\n")
        source_url = build_url(args.year, args.month, args.day)
    else:
        source_url = args.url

    try:
        session = make_session(use_cloudscraper=args.use_cloudscraper)
    except RuntimeError as exc:
        parser.exit(status=1, message=f"{exc}\n")

    try:
        soup, html_text = load_html_text_file(args.list_html) if args.list_html else fetch_html_text(session, source_url, args.timeout)
        entries = parse_leaderboard_page(soup, html_text, limit=args.limit)
    except requests.RequestException as exc:
        parser.exit(status=1, message=f"Request failed while scraping leaderboard: {exc}\n")

    products = entries
    if not args.skip_details:
        products = enrich_entries(
            session=session,
            entries=entries,
            timeout=args.timeout,
            delay_seconds=args.delay,
            detail_html_dir=args.detail_html_dir,
        )

    payload = {
        "source_url": source_url,
        "limit": args.limit,
        "products_count": len(products),
        "products": products,
    }

    if args.output == "-":
        sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False))
        sys.stdout.write("\n")
    else:
        write_json_file(Path(args.output), payload)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
