from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests import Session


BASE_URL = "https://www.toolify.ai"
DEFAULT_LIST_URL = f"{BASE_URL}/"
DEFAULT_OUTPUT = "toolify.json"
DEFAULT_TIMEOUT = 30
DEFAULT_DELAY_SECONDS = 0.5
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/135.0.0.0 Safari/537.36"
)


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
    if text in {"--", "n/a", "na"}:
        return None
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


def parse_float(value: str | None) -> float | None:
    if not value:
        return None
    match = re.search(r"\d+(?:\.\d+)?", value)
    return float(match.group(0)) if match else None


def make_session(use_cloudscraper: bool) -> Session:
    if use_cloudscraper:
        try:
            import cloudscraper  # type: ignore
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "cloudscraper is not installed. Install it or run without --no-cloudscraper."
            ) from exc
        session = cloudscraper.create_scraper(
            browser={"browser": "chrome", "platform": "darwin", "mobile": False}
        )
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


def fetch_html_text(session: Session, url: str, timeout: int) -> tuple[BeautifulSoup, str]:
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser"), response.text


def load_html_text_file(path: str | Path) -> tuple[BeautifulSoup, str]:
    html = Path(path).read_text(encoding="utf-8")
    return BeautifulSoup(html, "html.parser"), html


def extract_badges(card: Any) -> list[str]:
    badges: list[str] = []
    for node in card.select(".tool-item-featured-content-text > div"):
        classes = node.get("class") or []
        if "tool-name-wrapper" in classes:
            continue
        text = text_of(node)
        if text:
            badges.append(text)
    return badges


def extract_tags_from_links(nodes: list[Any]) -> list[str]:
    tags: list[str] = []
    for node in nodes:
        text = text_of(node)
        if not text:
            continue
        if text.startswith("#"):
            text = text[1:]
        tags.append(text)
    seen: set[str] = set()
    result: list[str] = []
    for tag in tags:
        if tag in seen:
            continue
        seen.add(tag)
        result.append(tag)
    return result


def dedupe_preserve_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def extract_card_thumbnail(card: Any) -> str | None:
    for selector in [".logo-blur-bg img[src]", ".tool-avatar img[src]", ".tool-top-wrapper img[src]"]:
        node = card.select_one(selector)
        src = attr_of(node, "src")
        if src:
            return src
    return None


def parse_tool_card(card: Any) -> dict[str, Any]:
    handle = attr_of(card, "data-handle")
    detail_path = f"/tool/{handle}" if handle else None
    detail_url = absolute_url(detail_path)
    name = text_of(card.select_one(".tool-name"))
    short_description = text_of(card.select_one(".tool-desc"))
    categories = extract_tags_from_links(card.select("a[href^='/category/']"))
    badges = extract_badges(card)
    is_sponsored = any(badge.lower() == "sponsor" for badge in badges)

    index_value = attr_of(card, "data-index")
    rank = int(index_value) + 1 if index_value and index_value.isdigit() else None

    return {
        "tool_id": attr_of(card, "data-advertisement_id") or handle,
        "rank": rank,
        "handle": handle,
        "name": name,
        "short_description": short_description,
        "detail_path": detail_path,
        "detail_url": detail_url,
        "thumbnail_url": extract_card_thumbnail(card),
        "badges": badges,
        "is_sponsored": is_sponsored,
        "tags": categories,
    }


def parse_list_page(
    soup: BeautifulSoup,
    limit: int | None,
    skip_sponsored: bool,
) -> list[dict[str, Any]]:
    cards = soup.select("section#index_now-0 .tools > div.tool-item")
    tools: list[dict[str, Any]] = []
    for card in cards:
        item = parse_tool_card(card)
        if skip_sponsored and item["is_sponsored"]:
            continue
        tools.append(item)
        if limit is not None and len(tools) >= limit:
            break
    return tools


def extract_detail_metric(soup: BeautifulSoup, label: str) -> str | None:
    label_node = soup.find(
        lambda tag: tag.name in {"div", "span"} and text_of(tag) == label
    )
    if label_node is None:
        return None
    row = label_node.parent
    if row is None:
        return None
    cells = row.find_all(recursive=False)
    if len(cells) < 2:
        return None
    return text_of(cells[1])


def extract_reviews_and_saved(soup: BeautifulSoup) -> tuple[int | None, int | None]:
    reviews = None
    saved = None
    for span in soup.select(".tool-detail-info span"):
        text = text_of(span)
        if not text:
            continue
        lowered = text.lower()
        if lowered.endswith(" reviews"):
            reviews = parse_count(text)
        elif lowered.endswith(" saved"):
            saved = parse_count(text)
    return reviews, saved


def extract_labels(soup: BeautifulSoup) -> list[str]:
    labels_root = soup.select_one(".tool-detail-info .flex.items-start.flex-wrap.mt-5")
    if labels_root is None:
        return []
    labels: list[str] = []
    for node in labels_root.select(".t-label"):
        if node.name == "a":
            continue
        text = text_of(node)
        if text:
            labels.append(text)
    return dedupe_preserve_order(labels)


def extract_categories(soup: BeautifulSoup) -> list[str]:
    labels_root = soup.select_one(".tool-detail-info .flex.items-start.flex-wrap.mt-5")
    if labels_root is None:
        return []
    return extract_tags_from_links(list(labels_root.select("a.go-category-link, a[href^='/category/']")))


def parse_detail_page(soup: BeautifulSoup, detail_url: str) -> dict[str, Any]:
    name = text_of(soup.select_one("h1.tool-name"))
    website_url = attr_of(soup.select_one("a.to-view-btn[href]"), "href")
    introduction = extract_detail_metric(soup, "Introduction:")
    added_on = extract_detail_metric(soup, "Added on:")
    monthly_visitors_text = extract_detail_metric(soup, "Monthly Visitors:")
    reviews_count, saved_count = extract_reviews_and_saved(soup)
    rating = parse_float(text_of(soup.select_one(".el-rate__text")))
    image_url = attr_of(soup.select_one(".w-pic img[src]"), "src")
    breadcrumb_links = soup.select(".breadcrumbs a[href^='/category/']")
    primary_category = text_of(breadcrumb_links[-1]) if breadcrumb_links else None

    return {
        "detail_url": detail_url,
        "product_name": name,
        "website_url": website_url,
        "long_description": introduction,
        "added_on": added_on,
        "monthly_visitors": parse_count(monthly_visitors_text),
        "monthly_visitors_text": monthly_visitors_text,
        "rating": rating,
        "reviews_count": reviews_count,
        "saved_count": saved_count,
        "labels": extract_labels(soup),
        "tags": extract_categories(soup),
        "primary_category": primary_category,
        "hero_image_url": image_url,
    }


def warm_toolify_session(session: Session, timeout: int) -> None:
    session.get(DEFAULT_LIST_URL, timeout=timeout)


def enrich_tools(
    session: Session,
    tools: list[dict[str, Any]],
    timeout: int,
    delay_seconds: float,
    detail_html_dir: str | None,
) -> list[dict[str, Any]]:
    detail_dir = Path(detail_html_dir) if detail_html_dir else None
    enriched: list[dict[str, Any]] = []

    for tool in tools:
        detail_url = tool.get("detail_url")
        detail = None
        detail_error = None

        if detail_url:
            try:
                soup = None
                if detail_dir and tool.get("handle"):
                    detail_path = detail_dir / f"{tool['handle']}.html"
                    if detail_path.exists():
                        soup, _ = load_html_text_file(detail_path)
                if soup is None:
                    soup, _ = fetch_html_text(session, detail_url, timeout)
                detail = parse_detail_page(soup, detail_url)
            except Exception as exc:  # pragma: no cover
                detail_error = str(exc)

        enriched.append(
            {
                **tool,
                "long_description": detail.get("long_description") if detail else None,
                "website_url": detail.get("website_url") if detail else None,
                "detail_tags": detail.get("tags") if detail else [],
                "labels": detail.get("labels") if detail else [],
                "product_name": detail.get("product_name") if detail else None,
                "added_on": detail.get("added_on") if detail else None,
                "monthly_visitors": detail.get("monthly_visitors") if detail else None,
                "monthly_visitors_text": detail.get("monthly_visitors_text") if detail else None,
                "rating": detail.get("rating") if detail else None,
                "reviews_count": detail.get("reviews_count") if detail else None,
                "saved_count": detail.get("saved_count") if detail else None,
                "primary_category": detail.get("primary_category") if detail else None,
                "hero_image_url": detail.get("hero_image_url") if detail else None,
                "detail_error": detail_error,
            }
        )

        if delay_seconds > 0:
            time.sleep(delay_seconds)

    return enriched


def write_json_file(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape Toolify today tools into JSON."
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_LIST_URL,
        help=f"List page URL to scrape. Default: {DEFAULT_LIST_URL}",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum number of tools to save. Default: 10",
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
        "--skip-sponsored",
        action="store_true",
        help="Skip tools marked with the Sponsor badge on the list page.",
    )
    parser.add_argument(
        "--skip-details",
        action="store_true",
        help="Only scrape the Toolify list page and skip detail-page enrichment.",
    )
    parser.add_argument(
        "--no-cloudscraper",
        action="store_true",
        help="Use plain requests instead of cloudscraper.",
    )
    parser.add_argument(
        "--list-html",
        help="Parse a saved Toolify list-page HTML file instead of fetching the list URL.",
    )
    parser.add_argument(
        "--detail-html-dir",
        help="Directory of saved Toolify detail-page HTML files named '<handle>.html'.",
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

    try:
        session = make_session(use_cloudscraper=not args.no_cloudscraper)
    except RuntimeError as exc:
        parser.exit(status=1, message=f"{exc}\n")

    try:
        if args.list_html:
            soup, _ = load_html_text_file(args.list_html)
        else:
            soup, _ = fetch_html_text(session, args.url, args.timeout)
        tools = parse_list_page(
            soup=soup,
            limit=args.limit,
            skip_sponsored=args.skip_sponsored,
        )
    except requests.RequestException as exc:
        parser.exit(status=1, message=f"Request failed while scraping Toolify list: {exc}\n")

    products = tools
    if not args.skip_details:
        try:
            warm_toolify_session(session, args.timeout)
        except requests.RequestException:
            pass
        products = enrich_tools(
            session=session,
            tools=tools,
            timeout=args.timeout,
            delay_seconds=args.delay,
            detail_html_dir=args.detail_html_dir,
        )

    payload = {
        "source_url": args.url,
        "limit": args.limit,
        "skip_sponsored": args.skip_sponsored,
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
