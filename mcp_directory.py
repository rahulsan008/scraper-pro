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


BASE_URL = "https://mcp.directory"
DEFAULT_LIST_URL = f"{BASE_URL}/skills"
DEFAULT_OUTPUT = "mcp_directory.json"
DEFAULT_TIMEOUT = 30
DEFAULT_DELAY_SECONDS = 0.25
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
    digits = re.sub(r"[^\d]", "", value)
    return int(digits) if digits else None


def make_session() -> Session:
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


def parse_recent_skills_from_embedded_data(html_text: str, limit: int | None) -> list[dict[str, Any]]:
    recent = extract_json_after_marker(html_text, '"recent":')
    if recent is None:
        match = re.search(r'\\"recent\\":(\[\{.*?\}\])(?:,\\"[A-Za-z_])', html_text, re.DOTALL)
        if match:
            try:
                recent = json.loads(match.group(1).encode("utf-8").decode("unicode_escape"))
            except json.JSONDecodeError:
                recent = None
    if not isinstance(recent, list):
        return []

    skills: list[dict[str, Any]] = []
    for item in recent:
        if not isinstance(item, dict):
            continue
        slug = clean_text(item.get("slug"))
        skills.append(
            {
                "skill_id": item.get("id"),
                "slug": slug,
                "name": clean_text(item.get("name")),
                "author": clean_text(item.get("author")),
                "short_description": clean_text(item.get("description")),
                "source_url": clean_text(item.get("sourceUrl")),
                "views": item.get("views"),
                "installs": item.get("installs"),
                "detail_path": f"/skills/{slug}" if slug else None,
                "detail_url": absolute_url(f"/skills/{slug}") if slug else None,
            }
        )
        if limit is not None and len(skills) >= limit:
            break

    return skills


def extract_install_command(soup: BeautifulSoup) -> str | None:
    code = soup.select_one("pre code")
    return text_of(code)


def extract_about_html(soup: BeautifulSoup) -> str | None:
    about = soup.select_one(".prose-readme")
    if about is None:
        return None
    return str(about)


def extract_about_text(soup: BeautifulSoup) -> str | None:
    about = soup.select_one(".prose-readme")
    return text_of(about)


def parse_detail_page(soup: BeautifulSoup, detail_url: str) -> dict[str, Any]:
    name = text_of(soup.select_one("h1"))
    author_link = soup.select_one("a[href^='/skills?q=']")
    author = None
    if author_link:
        author_text = text_of(author_link)
        if author_text:
            author = clean_text(author_text.replace("by ", "", 1))

    stat_items = soup.select("div.flex.items-center.gap-1\\.5.text-xs.text-muted-foreground")
    views = parse_count(text_of(stat_items[0])) if len(stat_items) >= 1 else None
    installs = parse_count(text_of(stat_items[1])) if len(stat_items) >= 2 else None

    short_description = None
    h1 = soup.select_one("h1")
    if h1 is not None:
        for sibling in h1.parent.find_all_next(limit=20):
            if sibling.name == "p":
                short_description = text_of(sibling)
                if short_description:
                    break

    source_link = None
    for link in soup.select("a[href]"):
        href = attr_of(link, "href")
        label = text_of(link)
        if href and "github.com" in href and label in {"Source", "Source Code"}:
            source_link = href
            break

    install_command = extract_install_command(soup)
    download_url = None
    if install_command:
        match = re.search(r'https://mcp\.directory/api/skills/download/\d+', install_command)
        if match:
            download_url = match.group(0)

    install_path = None
    install_hint = soup.find(string=lambda s: s and "Installs to" in s)
    if install_hint:
        install_text = clean_text(install_hint.parent.get_text("", strip=True).replace("Installs to", "", 1))
        install_path = install_text.replace(" / ", "/") if install_text else None

    author_summary = None
    for paragraph in soup.select("p"):
        text = text_of(paragraph)
        if text and "skills published" in text:
            author_summary = text
            break

    return {
        "detail_url": detail_url,
        "name": name,
        "author": author,
        "short_description": short_description,
        "views": views,
        "installs": installs,
        "github_url": source_link,
        "source_url": source_link,
        "install_command": install_command,
        "download_url": download_url,
        "install_path": install_path,
        "about_skill_text": extract_about_text(soup),
        "about_skill_html": extract_about_html(soup),
        "author_summary": author_summary,
    }


def enrich_skills(
    session: Session,
    skills: list[dict[str, Any]],
    timeout: int,
    delay_seconds: float,
    detail_html_dir: str | None,
) -> list[dict[str, Any]]:
    detail_dir = Path(detail_html_dir) if detail_html_dir else None
    enriched: list[dict[str, Any]] = []

    for skill in skills:
        detail_url = skill.get("detail_url")
        detail = None
        detail_error = None

        if detail_url:
            try:
                soup = None
                if detail_dir and skill.get("slug"):
                    detail_path = detail_dir / f"{skill['slug']}.html"
                    if detail_path.exists():
                        soup, _ = load_html_text_file(detail_path)
                if soup is None:
                    soup, _ = fetch_html_text(session, detail_url, timeout)
                detail = parse_detail_page(soup, detail_url)
            except Exception as exc:  # pragma: no cover
                detail_error = str(exc)

        enriched.append(
            {
                **skill,
                "short_description": detail.get("short_description") if detail and detail.get("short_description") else skill.get("short_description"),
                "github_url": detail.get("github_url") if detail else skill.get("source_url"),
                "source_url": detail.get("source_url") if detail else skill.get("source_url"),
                "install_command": detail.get("install_command") if detail else None,
                "download_url": detail.get("download_url") if detail else None,
                "install_path": detail.get("install_path") if detail else None,
                "about_skill_text": detail.get("about_skill_text") if detail else None,
                "about_skill_html": detail.get("about_skill_html") if detail else None,
                "author_summary": detail.get("author_summary") if detail else None,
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
        description="Scrape mcp.directory recently added skills into JSON."
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_LIST_URL,
        help=f"Skills page URL to scrape. Default: {DEFAULT_LIST_URL}",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum number of skills to save. Default: 10",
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
        "--skip-details",
        action="store_true",
        help="Only scrape the list page and skip skill detail pages.",
    )
    parser.add_argument(
        "--list-html",
        help="Parse a saved skills-page HTML file instead of fetching the live page.",
    )
    parser.add_argument(
        "--detail-html-dir",
        help="Directory of saved skill detail HTML files named '<slug>.html'.",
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

    session = make_session()

    try:
        if args.list_html:
            _, html_text = load_html_text_file(args.list_html)
        else:
            _, html_text = fetch_html_text(session, args.url, args.timeout)
        skills = parse_recent_skills_from_embedded_data(html_text, args.limit)
    except requests.RequestException as exc:
        parser.exit(status=1, message=f"Request failed while scraping mcp.directory skills: {exc}\n")

    products = skills
    if not args.skip_details:
        products = enrich_skills(
            session=session,
            skills=skills,
            timeout=args.timeout,
            delay_seconds=args.delay,
            detail_html_dir=args.detail_html_dir,
        )

    payload = {
        "source_url": args.url,
        "limit": args.limit,
        "skills_count": len(products),
        "skills": products,
    }

    if args.output == "-":
        sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False))
        sys.stdout.write("\n")
    else:
        write_json_file(Path(args.output), payload)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
