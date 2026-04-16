from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from uuid import uuid4
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException
from dotenv import load_dotenv
from pydantic import BaseModel, Field, model_validator

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

app = FastAPI(title="Tool Import API", version="1.0.0")


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text or None


def slugify(value: str) -> str:
    text = clean_text(value) or "tool"
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return slug or "tool"


def parse_json_input(file_path: str | None, payload: dict[str, Any] | list[Any] | None) -> Any:
    if payload is not None:
        return payload
    if file_path:
        return json.loads(Path(file_path).read_text(encoding="utf-8"))
    raise HTTPException(status_code=400, detail="Provide either filePath or payload.")


def load_json_file(file_path: str | Path) -> Any:
    return json.loads(Path(file_path).read_text(encoding="utf-8"))


def generate_row_id() -> str:
    return str(uuid4())


def current_timestamp() -> datetime:
    return datetime.now(UTC)


def mask_database_url(database_url: str | None) -> str | None:
    if not database_url:
        return None
    parsed = urlparse(database_url)
    if parsed.scheme in {"postgres", "postgresql"}:
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        db = parsed.path.lstrip("/")
        user = parsed.username or ""
        auth = f"{user}:***@" if user else ""
        return f"{parsed.scheme}://{auth}{host}{port}/{db}"
    if parsed.scheme == "sqlite":
        return f"sqlite:///{parsed.path}"
    return f"{parsed.scheme}://***"


def choose_task(*values: str | None) -> str:
    for value in values:
        cleaned = clean_text(value)
        if cleaned:
            return cleaned
    return "General"


def normalize_producthunt_item(
    item: dict[str, Any],
    author_id: str,
    is_featured: bool,
    install_youtube_url: str | None,
) -> dict[str, Any]:
    post_id = clean_text(str(item.get("post_id"))) if item.get("post_id") is not None else None
    if not post_id:
        raise ValueError("Missing producthunt post_id")

    base_slug = item.get("product_path") or item.get("product_name") or item.get("name") or post_id
    normalized_slug = slugify(str(base_slug).split("/")[-1])

    return {
        "listingId": f"producthunt:{post_id}",
        "toolslug": normalized_slug,
        "name": clean_text(item.get("name")) or clean_text(item.get("product_name")) or normalized_slug,
        "task": choose_task(
            item.get("primary_category"),
            (item.get("tags") or [None])[0],
            (item.get("launch_tags") or [None])[0],
        ),
        "websiteUrl": clean_text(item.get("website_url")),
        "shortDescription": clean_text(item.get("short_description")),
        "opens": item.get("upvotes"),
        "saves": item.get("comments_count"),
        "installYoutubeUrl": clean_text(install_youtube_url),
        "isFeatured": bool(is_featured),
        "authorId": author_id,
        "meta": {
            "source": "producthunt",
            "longDescription": clean_text(item.get("long_description")),
            "productName": clean_text(item.get("product_name")),
            "productTagline": clean_text(item.get("product_tagline")),
            "tags": item.get("tags") or [],
            "launchTags": item.get("launch_tags") or [],
            "detailUrl": clean_text(item.get("product_url")),
            "thumbnailUrl": clean_text(item.get("thumbnail_url")),
        },
    }


def normalize_toolify_item(
    item: dict[str, Any],
    author_id: str,
    is_featured: bool,
    install_youtube_url: str | None,
) -> dict[str, Any]:
    handle = clean_text(item.get("handle"))
    tool_id = clean_text(str(item.get("tool_id"))) if item.get("tool_id") is not None else handle
    if not tool_id:
        raise ValueError("Missing toolify tool_id/handle")

    normalized_slug = slugify(handle or item.get("name") or tool_id)

    return {
        "listingId": f"toolify:{tool_id}",
        "toolslug": normalized_slug,
        "name": clean_text(item.get("name")) or normalized_slug,
        "task": choose_task(
            item.get("primary_category"),
            (item.get("detail_tags") or [None])[0],
            (item.get("tags") or [None])[0],
        ),
        "websiteUrl": clean_text(item.get("website_url")),
        "shortDescription": clean_text(item.get("short_description")),
        "opens": item.get("monthly_visitors"),
        "saves": item.get("saved_count"),
        "installYoutubeUrl": clean_text(install_youtube_url),
        "isFeatured": bool(is_featured),
        "authorId": author_id,
        "meta": {
            "source": "toolify",
            "longDescription": clean_text(item.get("long_description")),
            "detailTags": item.get("detail_tags") or [],
            "tags": item.get("tags") or [],
            "labels": item.get("labels") or [],
            "detailUrl": clean_text(item.get("detail_url")),
            "thumbnailUrl": clean_text(item.get("thumbnail_url")),
            "heroImageUrl": clean_text(item.get("hero_image_url")),
            "addedOn": clean_text(item.get("added_on")),
            "monthlyVisitorsText": clean_text(item.get("monthly_visitors_text")),
            "rating": item.get("rating"),
            "reviewsCount": item.get("reviews_count"),
        },
    }


def normalize_mcp_directory_item(
    item: dict[str, Any],
    author_id: str,
    is_featured: bool,
    install_youtube_url: str | None,
) -> dict[str, Any]:
    slug = clean_text(item.get("slug"))
    skill_id = clean_text(str(item.get("skill_id"))) if item.get("skill_id") is not None else slug
    if not skill_id:
        raise ValueError("Missing mcp_directory skill_id/slug")

    github_url = clean_text(item.get("github_url")) or clean_text(item.get("source_url"))
    repo_owner = ""
    repo_name = ""
    if github_url:
        match = re.search(r"github\.com/([^/]+)/([^/#?]+)", github_url)
        if match:
            repo_owner = match.group(1)
            repo_name = match.group(2)

    about_text = clean_text(item.get("about_skill_text"))
    summary = clean_text(item.get("short_description")) or about_text or f"MCP skill: {slug or skill_id}"

    return {
        "name": clean_text(item.get("name")) or slug or f"skill-{skill_id}",
        "slug": slug or slugify(item.get("name") or skill_id),
        "repoOwner": repo_owner,
        "repoName": repo_name,
        "installCmd": clean_text(item.get("install_command")) or "",
        "summary": summary,
        "skillMd": about_text or summary,
        "category": "MCP Skills",
        "tags": [],
        "status": "PENDING",
        "isMonetized": False,
        "priceCents": None,
        "currency": "usd",
        "isOfficial": False,
        "isAudited": False,
        "isFeatured": bool(is_featured),
        "weeklyInstalls": 0,
        "totalInstalls": item.get("installs") or 0,
        "githubStars": 0,
        "installYoutubeUrl": clean_text(install_youtube_url),
        "authorId": author_id,
        "meta": {
            "source": "mcp_directory",
            "skillId": skill_id,
            "longDescription": about_text,
            "author": clean_text(item.get("author")),
            "githubUrl": clean_text(item.get("github_url")),
            "sourceUrl": clean_text(item.get("source_url")),
            "detailUrl": clean_text(item.get("detail_url")),
            "installCommand": clean_text(item.get("install_command")),
            "downloadUrl": clean_text(item.get("download_url")),
            "installPath": clean_text(item.get("install_path")),
            "aboutSkillHtml": item.get("about_skill_html"),
            "authorSummary": clean_text(item.get("author_summary")),
            "views": item.get("views"),
            "installs": item.get("installs"),
        },
    }


def normalize_tools(
    source: str,
    raw_data: Any,
    author_id: str,
    is_featured: bool,
    install_youtube_url: str | None,
) -> list[dict[str, Any]]:
    if isinstance(raw_data, dict):
        items = raw_data.get("products") or raw_data.get("skills") or raw_data.get("tools") or raw_data.get("listings")
    elif isinstance(raw_data, list):
        items = raw_data
    else:
        raise HTTPException(status_code=400, detail="Unsupported payload shape.")

    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="Could not find an array of items in the payload.")

    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if source == "producthunt":
            normalized.append(
                normalize_producthunt_item(
                    item=item,
                    author_id=author_id,
                    is_featured=is_featured,
                    install_youtube_url=install_youtube_url,
                )
            )
        elif source == "toolify":
            normalized.append(
                normalize_toolify_item(
                    item=item,
                    author_id=author_id,
                    is_featured=is_featured,
                    install_youtube_url=install_youtube_url,
                )
            )
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported source: {source}")

    return normalized


def normalize_skills(
    source: str,
    raw_data: Any,
    author_id: str,
    is_featured: bool,
    install_youtube_url: str | None,
) -> list[dict[str, Any]]:
    if source not in {"mcp_directory", "skills"}:
        raise HTTPException(status_code=400, detail=f"Unsupported skill source: {source}")

    if isinstance(raw_data, dict):
        items = raw_data.get("skills") or raw_data.get("products") or raw_data.get("tools") or raw_data.get("listings")
    elif isinstance(raw_data, list):
        items = raw_data
    else:
        raise HTTPException(status_code=400, detail="Unsupported payload shape.")

    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="Could not find an array of items in the payload.")

    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        normalized.append(
            normalize_mcp_directory_item(
                item=item,
                author_id=author_id,
                is_featured=is_featured,
                install_youtube_url=install_youtube_url,
            )
        )
    return normalized


def run_command(command: list[str]) -> None:
    result = subprocess.run(command, capture_output=True, text=True, cwd=BASE_DIR)
    if result.returncode != 0:
        raise HTTPException(
            status_code=500,
            detail=result.stderr.strip() or result.stdout.strip() or f"Command failed: {' '.join(command)}",
        )


def scrape_producthunt_to_temp(
    year: int | None,
    month: int | None,
    day: int | None,
    limit: int,
    timeout: int,
    delay: float,
    skip_details: bool,
) -> tuple[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
        output_path = handle.name

    command = [
        sys.executable,
        str(BASE_DIR / "producthunt.py"),
        "--limit",
        str(limit),
        "--timeout",
        str(timeout),
        "--delay",
        str(delay),
        "--use-cloudscraper",
        "--output",
        output_path,
    ]
    if skip_details:
        command.append("--skip-details")
    if year is not None and month is not None and day is not None:
        command.extend(["--year", str(year), "--month", str(month), "--day", str(day)])

    run_command(command)
    return output_path, load_json_file(output_path)


def scrape_toolify_to_temp(
    limit: int,
    timeout: int,
    delay: float,
    skip_details: bool,
    skip_sponsored: bool,
) -> tuple[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
        output_path = handle.name

    command = [
        sys.executable,
        str(BASE_DIR / "toolify.py"),
        "--limit",
        str(limit),
        "--timeout",
        str(timeout),
        "--delay",
        str(delay),
        "--output",
        output_path,
    ]
    if skip_details:
        command.append("--skip-details")
    if skip_sponsored:
        command.append("--skip-sponsored")

    run_command(command)
    return output_path, load_json_file(output_path)


def scrape_mcp_directory_to_temp(
    limit: int,
    timeout: int,
    delay: float,
    skip_details: bool,
) -> tuple[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
        output_path = handle.name

    command = [
        sys.executable,
        str(BASE_DIR / "mcp_directory.py"),
        "--limit",
        str(limit),
        "--timeout",
        str(timeout),
        "--delay",
        str(delay),
        "--output",
        output_path,
    ]
    if skip_details:
        command.append("--skip-details")

    run_command(command)
    return output_path, load_json_file(output_path)


def cleanup_temp_files(paths: list[str]) -> None:
    for path in paths:
        try:
            os.unlink(path)
        except OSError:
            pass


def sqlite_path_from_database_url(database_url: str) -> str:
    if database_url.startswith("sqlite:///"):
        return database_url.removeprefix("sqlite:///")
    if database_url.startswith("sqlite://"):
        return database_url.removeprefix("sqlite://")
    parsed = urlparse(database_url)
    return parsed.path


def insert_tools_sqlite(database_url: str, tools: list[dict[str, Any]]) -> int:
    db_path = sqlite_path_from_database_url(database_url)
    if not db_path:
        raise HTTPException(
            status_code=500,
            detail="DATABASE_URL points to sqlite but no database file path was provided.",
        )
    connection = sqlite3.connect(db_path)
    try:
        cursor = connection.cursor()
        for tool in tools:
            row = tool_db_view(tool)
            cursor.execute(
                """
                INSERT INTO "Tool" (
                  "id",
                  "listingId",
                  "toolslug",
                  "name",
                  "task",
                  "status",
                  "websiteUrl",
                  "shortDescription",
                  "opens",
                  "saves",
                  "installYoutubeUrl",
                  "isFeatured",
                  "authorId",
                  "createdAt",
                  "updatedAt"
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT("listingId") DO UPDATE SET
                  "toolslug"=excluded."toolslug",
                  "name"=excluded."name",
                  "task"=excluded."task",
                  "status"=excluded."status",
                  "websiteUrl"=excluded."websiteUrl",
                  "shortDescription"=excluded."shortDescription",
                  "opens"=excluded."opens",
                  "saves"=excluded."saves",
                  "installYoutubeUrl"=excluded."installYoutubeUrl",
                  "isFeatured"=excluded."isFeatured",
                  "authorId"=excluded."authorId",
                  "updatedAt"=CURRENT_TIMESTAMP
                """,
                (
                    row["id"],
                    row["listingId"],
                    row["toolslug"],
                    row["name"],
                    row["task"],
                    row["status"],
                    row["websiteUrl"],
                    row["shortDescription"],
                    row["opens"],
                    row["saves"],
                    row["installYoutubeUrl"],
                    1 if row["isFeatured"] else 0,
                    row["authorId"],
                    row["createdAt"],
                    row["updatedAt"],
                ),
            )
        connection.commit()
        return len(tools)
    finally:
        connection.close()


def fetch_existing_toolslug_owner_sqlite(database_url: str, slug: str) -> str | None:
    db_path = sqlite_path_from_database_url(database_url)
    if not db_path:
        return None
    connection = sqlite3.connect(db_path)
    try:
        cursor = connection.cursor()
        cursor.execute('SELECT "listingId" FROM "Tool" WHERE "toolslug" = ? LIMIT 1', (slug,))
        row = cursor.fetchone()
        return row[0] if row else None
    finally:
        connection.close()


def insert_tools_postgres(database_url: str, tools: list[dict[str, Any]]) -> int:
    if psycopg is None:
        raise HTTPException(
            status_code=500,
            detail="psycopg is not installed. Install it to use PostgreSQL from the server process.",
        )

    statement = """
        INSERT INTO "Tool" (
          "id",
          "listingId",
          "toolslug",
          "name",
          "task",
          "status",
          "websiteUrl",
          "shortDescription",
          "opens",
          "saves",
          "installYoutubeUrl",
          "isFeatured",
          "authorId",
          "createdAt",
          "updatedAt"
        )
        VALUES (
          %(id)s,
          %(listingId)s,
          %(toolslug)s,
          %(name)s,
          %(task)s,
          %(status)s,
          %(websiteUrl)s,
          %(shortDescription)s,
          %(opens)s,
          %(saves)s,
          %(installYoutubeUrl)s,
          %(isFeatured)s,
          %(authorId)s,
          %(createdAt)s,
          %(updatedAt)s
        )
        ON CONFLICT ("listingId") DO UPDATE SET
          "toolslug" = EXCLUDED."toolslug",
          "name" = EXCLUDED."name",
          "task" = EXCLUDED."task",
          "status" = EXCLUDED."status",
          "websiteUrl" = EXCLUDED."websiteUrl",
          "shortDescription" = EXCLUDED."shortDescription",
          "opens" = EXCLUDED."opens",
          "saves" = EXCLUDED."saves",
          "installYoutubeUrl" = EXCLUDED."installYoutubeUrl",
          "isFeatured" = EXCLUDED."isFeatured",
          "authorId" = EXCLUDED."authorId",
          "updatedAt" = NOW()
    """
    rows = [tool_db_view(tool) for tool in tools]

    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.executemany(statement, rows)
            connection.commit()
        return len(tools)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"PostgreSQL insert failed for DATABASE_URL={mask_database_url(database_url)}: {exc}",
        ) from exc


def fetch_existing_toolslug_owner_postgres(database_url: str, slug: str) -> str | None:
    if psycopg is None:
        raise HTTPException(
            status_code=500,
            detail="psycopg is not installed. Install it to use PostgreSQL from the server process.",
        )
    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SELECT "listingId" FROM "Tool" WHERE "toolslug" = %s LIMIT 1', (slug,))
                row = cursor.fetchone()
                return row[0] if row else None
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed checking existing toolslug for DATABASE_URL={mask_database_url(database_url)}: {exc}",
        ) from exc


def fetch_existing_toolslug_owner(database_url: str, slug: str) -> str | None:
    if database_url.startswith("sqlite:"):
        return fetch_existing_toolslug_owner_sqlite(database_url, slug)
    if database_url.startswith("postgres://") or database_url.startswith("postgresql://"):
        return fetch_existing_toolslug_owner_postgres(database_url, slug)
    raise HTTPException(
        status_code=500,
        detail="Unsupported DATABASE_URL. Supported schemes: sqlite, postgres, postgresql.",
    )


def assign_unique_toolslugs(tools: list[dict[str, Any]], database_url: str | None = None) -> list[dict[str, Any]]:
    assigned: set[str] = set()
    for tool in tools:
        base_slug = slugify(tool.get("toolslug") or tool.get("name") or "tool")
        candidate = base_slug
        suffix = 2
        while True:
            if candidate in assigned:
                candidate = f"{base_slug}-{suffix}"
                suffix += 1
                continue
            owner = fetch_existing_toolslug_owner(database_url, candidate) if database_url else None
            if owner is None or owner == tool["listingId"]:
                tool["toolslug"] = candidate
                assigned.add(candidate)
                break
            candidate = f"{base_slug}-{suffix}"
            suffix += 1
    return tools


def tool_db_view(tool: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": generate_row_id(),
        "listingId": tool["listingId"],
        "toolslug": tool["toolslug"],
        "name": tool["name"],
        "task": tool["task"],
        "status": "PENDING",
        "websiteUrl": tool["websiteUrl"],
        "shortDescription": tool["shortDescription"],
        "opens": tool["opens"],
        "saves": tool["saves"],
        "installYoutubeUrl": tool["installYoutubeUrl"],
        "isFeatured": tool["isFeatured"],
        "authorId": tool["authorId"],
        "createdAt": current_timestamp(),
        "updatedAt": current_timestamp(),
    }


def insert_tools(database_url: str, tools: list[dict[str, Any]]) -> int:
    tools = assign_unique_toolslugs(tools, database_url=database_url)
    if database_url.startswith("sqlite:"):
        return insert_tools_sqlite(database_url, tools)
    if database_url.startswith("postgres://") or database_url.startswith("postgresql://"):
        return insert_tools_postgres(database_url, tools)
    raise HTTPException(
        status_code=500,
        detail="Unsupported DATABASE_URL. Supported schemes: sqlite, postgres, postgresql.",
    )


def skill_db_view(skill: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": generate_row_id(),
        "name": skill["name"],
        "slug": skill["slug"],
        "repoOwner": skill["repoOwner"],
        "repoName": skill["repoName"],
        "installCmd": skill["installCmd"],
        "summary": skill["summary"],
        "skillMd": skill["skillMd"],
        "category": skill["category"],
        "tags": skill["tags"],
        "status": skill["status"],
        "isMonetized": skill["isMonetized"],
        "priceCents": skill["priceCents"],
        "currency": skill["currency"],
        "isOfficial": skill["isOfficial"],
        "isAudited": skill["isAudited"],
        "isFeatured": skill["isFeatured"],
        "weeklyInstalls": skill["weeklyInstalls"],
        "totalInstalls": skill["totalInstalls"],
        "githubStars": skill["githubStars"],
        "installYoutubeUrl": skill["installYoutubeUrl"],
        "authorId": skill["authorId"],
        "createdAt": current_timestamp(),
        "updatedAt": current_timestamp(),
    }


def insert_skills_sqlite(database_url: str, skills: list[dict[str, Any]]) -> int:
    db_path = sqlite_path_from_database_url(database_url)
    if not db_path:
        raise HTTPException(status_code=500, detail="DATABASE_URL points to sqlite but no database file path was provided.")
    connection = sqlite3.connect(db_path)
    try:
        cursor = connection.cursor()
        for skill in skills:
            row = skill_db_view(skill)
            cursor.execute(
                """
                INSERT INTO "Skill" (
                  "id",
                  "name", "slug", "repoOwner", "repoName", "installCmd", "summary", "skillMd",
                  "category", "tags", "status", "isMonetized", "priceCents", "currency",
                  "isOfficial", "isAudited", "isFeatured", "weeklyInstalls", "totalInstalls",
                  "githubStars", "installYoutubeUrl", "authorId", "createdAt", "updatedAt"
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT("slug") DO UPDATE SET
                  "name"=excluded."name",
                  "repoOwner"=excluded."repoOwner",
                  "repoName"=excluded."repoName",
                  "installCmd"=excluded."installCmd",
                  "summary"=excluded."summary",
                  "skillMd"=excluded."skillMd",
                  "category"=excluded."category",
                  "tags"=excluded."tags",
                  "status"=excluded."status",
                  "isMonetized"=excluded."isMonetized",
                  "priceCents"=excluded."priceCents",
                  "currency"=excluded."currency",
                  "isOfficial"=excluded."isOfficial",
                  "isAudited"=excluded."isAudited",
                  "isFeatured"=excluded."isFeatured",
                  "weeklyInstalls"=excluded."weeklyInstalls",
                  "totalInstalls"=excluded."totalInstalls",
                  "githubStars"=excluded."githubStars",
                  "installYoutubeUrl"=excluded."installYoutubeUrl",
                  "authorId"=excluded."authorId",
                  "updatedAt"=CURRENT_TIMESTAMP
                """,
                (
                    row["id"], row["name"], row["slug"], row["repoOwner"], row["repoName"], row["installCmd"], row["summary"],
                    row["skillMd"], row["category"], json.dumps(row["tags"]), row["status"], 1 if row["isMonetized"] else 0,
                    row["priceCents"], row["currency"], 1 if row["isOfficial"] else 0, 1 if row["isAudited"] else 0,
                    1 if row["isFeatured"] else 0, row["weeklyInstalls"], row["totalInstalls"], row["githubStars"],
                    row["installYoutubeUrl"], row["authorId"], row["createdAt"], row["updatedAt"],
                ),
            )
        connection.commit()
        return len(skills)
    finally:
        connection.close()


def insert_skills_postgres(database_url: str, skills: list[dict[str, Any]]) -> int:
    if psycopg is None:
        raise HTTPException(status_code=500, detail="psycopg is not installed. Install it to use PostgreSQL from the server process.")

    statement = """
        INSERT INTO "Skill" (
          "id",
          "name", "slug", "repoOwner", "repoName", "installCmd", "summary", "skillMd",
          "category", "tags", "status", "isMonetized", "priceCents", "currency",
          "isOfficial", "isAudited", "isFeatured", "weeklyInstalls", "totalInstalls",
          "githubStars", "installYoutubeUrl", "authorId", "createdAt", "updatedAt"
        )
        VALUES (
          %(id)s, %(name)s, %(slug)s, %(repoOwner)s, %(repoName)s, %(installCmd)s, %(summary)s, %(skillMd)s,
          %(category)s, %(tags)s, %(status)s, %(isMonetized)s, %(priceCents)s, %(currency)s,
          %(isOfficial)s, %(isAudited)s, %(isFeatured)s, %(weeklyInstalls)s, %(totalInstalls)s,
          %(githubStars)s, %(installYoutubeUrl)s, %(authorId)s, %(createdAt)s, %(updatedAt)s
        )
        ON CONFLICT ("slug") DO UPDATE SET
          "name" = EXCLUDED."name",
          "repoOwner" = EXCLUDED."repoOwner",
          "repoName" = EXCLUDED."repoName",
          "installCmd" = EXCLUDED."installCmd",
          "summary" = EXCLUDED."summary",
          "skillMd" = EXCLUDED."skillMd",
          "category" = EXCLUDED."category",
          "tags" = EXCLUDED."tags",
          "status" = EXCLUDED."status",
          "isMonetized" = EXCLUDED."isMonetized",
          "priceCents" = EXCLUDED."priceCents",
          "currency" = EXCLUDED."currency",
          "isOfficial" = EXCLUDED."isOfficial",
          "isAudited" = EXCLUDED."isAudited",
          "isFeatured" = EXCLUDED."isFeatured",
          "weeklyInstalls" = EXCLUDED."weeklyInstalls",
          "totalInstalls" = EXCLUDED."totalInstalls",
          "githubStars" = EXCLUDED."githubStars",
          "installYoutubeUrl" = EXCLUDED."installYoutubeUrl",
          "authorId" = EXCLUDED."authorId",
          "updatedAt" = NOW()
    """
    rows = [skill_db_view(skill) for skill in skills]

    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                cursor.executemany(statement, rows)
            connection.commit()
        return len(skills)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"PostgreSQL skill insert failed for DATABASE_URL={mask_database_url(database_url)}: {exc}",
        ) from exc


def insert_skills(database_url: str, skills: list[dict[str, Any]]) -> int:
    if database_url.startswith("sqlite:"):
        return insert_skills_sqlite(database_url, skills)
    if database_url.startswith("postgres://") or database_url.startswith("postgresql://"):
        return insert_skills_postgres(database_url, skills)
    raise HTTPException(
        status_code=500,
        detail="Unsupported DATABASE_URL. Supported schemes: sqlite, postgres, postgresql.",
    )


class ImportToolsRequest(BaseModel):
    source: Literal["producthunt", "toolify", "both"]
    authorId: str = Field(..., min_length=1)
    filePath: str | None = None
    payload: dict[str, Any] | list[Any] | None = None
    isFeatured: bool = False
    installYoutubeUrl: str | None = None
    dryRun: bool = False
    autoScrape: bool = True

    producthuntYear: int | None = 2026
    producthuntMonth: int | None = 4
    producthuntDay: int | None = 15
    producthuntLimit: int = 10
    toolifyLimit: int = 10
    mcpDirectoryLimit: int = 10
    timeout: int = 30
    delay: float = 0.5
    skipDetails: bool = False
    skipSponsored: bool = True

    @model_validator(mode="after")
    def validate_input(self) -> "ImportToolsRequest":
        if not self.autoScrape and not self.filePath and self.payload is None:
            raise ValueError("Provide filePath or payload when autoScrape is false.")
        return self


class ImportSkillsRequest(BaseModel):
    source: Literal["mcp_directory", "skills"]
    authorId: str = Field(..., min_length=1)
    filePath: str | None = None
    payload: dict[str, Any] | list[Any] | None = None
    isFeatured: bool = False
    installYoutubeUrl: str | None = None
    dryRun: bool = False
    autoScrape: bool = True
    mcpDirectoryLimit: int = 10
    timeout: int = 30
    delay: float = 0.5
    skipDetails: bool = False

    @model_validator(mode="after")
    def validate_input(self) -> "ImportSkillsRequest":
        if not self.autoScrape and not self.filePath and self.payload is None:
            raise ValueError("Provide filePath or payload when autoScrape is false.")
        return self


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/debug/db")
def debug_db() -> dict[str, Any]:
    database_url = os.getenv("DATABASE_URL")
    return {
        "databaseUrlSet": bool(database_url),
        "databaseUrlMasked": mask_database_url(database_url),
        "databaseScheme": urlparse(database_url).scheme if database_url else None,
        "psycopgInstalled": psycopg is not None,
    }


@app.post("/tools")
def import_tools(request: ImportToolsRequest) -> dict[str, Any]:
    temp_files: list[str] = []
    normalized_by_source: dict[str, list[dict[str, Any]]] = {}

    try:
        if request.autoScrape:
            sources = ["producthunt", "toolify"] if request.source == "both" else [request.source]
            for source in sources:
                if source == "producthunt":
                    temp_path, raw_data = scrape_producthunt_to_temp(
                        year=request.producthuntYear,
                        month=request.producthuntMonth,
                        day=request.producthuntDay,
                        limit=request.producthuntLimit,
                        timeout=request.timeout,
                        delay=request.delay,
                        skip_details=request.skipDetails,
                    )
                elif source == "toolify":
                    temp_path, raw_data = scrape_toolify_to_temp(
                        limit=request.toolifyLimit,
                        timeout=request.timeout,
                        delay=request.delay,
                        skip_details=request.skipDetails,
                        skip_sponsored=request.skipSponsored,
                    )
                temp_files.append(temp_path)
                normalized_by_source[source] = normalize_tools(
                    source=source,
                    raw_data=raw_data,
                    author_id=request.authorId,
                    is_featured=request.isFeatured,
                    install_youtube_url=request.installYoutubeUrl,
                )
        else:
            raw_data = parse_json_input(request.filePath, request.payload)
            if request.source == "both":
                raise HTTPException(status_code=400, detail="source='both' requires autoScrape=true.")
            normalized_by_source[request.source] = normalize_tools(
                source=request.source,
                raw_data=raw_data,
                author_id=request.authorId,
                is_featured=request.isFeatured,
                install_youtube_url=request.installYoutubeUrl,
            )

        all_tools = [tool for tools in normalized_by_source.values() for tool in tools]
        if request.dryRun:
            all_tools = assign_unique_toolslugs(all_tools)

            return {
                "source": request.source,
                "autoScrape": request.autoScrape,
                "count": len(all_tools),
                "countsBySource": {key: len(value) for key, value in normalized_by_source.items()},
                "tempFiles": temp_files,
                "tools": [
                    {
                        **tool_db_view(tool),
                        "meta": tool.get("meta", {}),
                    }
                    for tool in all_tools
                ],
            }

        database_url = os.getenv("DATABASE_URL")
        if not database_url:
            raise HTTPException(
                status_code=500,
                detail="DATABASE_URL is not set. Export a postgres/postgresql/sqlite DATABASE_URL before calling /tools with dryRun=false.",
            )

        inserted = insert_tools(database_url=database_url, tools=all_tools)
        return {
            "source": request.source,
            "autoScrape": request.autoScrape,
            "count": inserted,
            "countsBySource": {key: len(value) for key, value in normalized_by_source.items()},
            "message": f"Imported {inserted} tools.",
        }
    finally:
        cleanup_temp_files(temp_files)


@app.post("/skills")
def import_skills(request: ImportSkillsRequest) -> dict[str, Any]:
    temp_files: list[str] = []
    try:
        if request.autoScrape:
            temp_path, raw_data = scrape_mcp_directory_to_temp(
                limit=request.mcpDirectoryLimit,
                timeout=request.timeout,
                delay=request.delay,
                skip_details=request.skipDetails,
            )
            temp_files.append(temp_path)
        else:
            raw_data = parse_json_input(request.filePath, request.payload)

        skills = normalize_skills(
            source=request.source,
            raw_data=raw_data,
            author_id=request.authorId,
            is_featured=request.isFeatured,
            install_youtube_url=request.installYoutubeUrl,
        )

        if request.dryRun:
            return {
                "source": request.source,
                "autoScrape": request.autoScrape,
                "count": len(skills),
                "tempFiles": temp_files,
                "skills": [{**skill_db_view(skill), "meta": skill.get("meta", {})} for skill in skills],
            }

        database_url = os.getenv("DATABASE_URL")
        if not database_url:
            raise HTTPException(
                status_code=500,
                detail="DATABASE_URL is not set. Export a postgres/postgresql/sqlite DATABASE_URL before calling /skills with dryRun=false.",
            )

        inserted = insert_skills(database_url=database_url, skills=skills)
        return {
            "source": request.source,
            "autoScrape": request.autoScrape,
            "count": inserted,
            "message": f"Imported {inserted} skills.",
        }
    finally:
        cleanup_temp_files(temp_files)


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run Tool Import API")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    return parser


if __name__ == "__main__":
    import uvicorn

    args = build_cli_parser().parse_args()
    uvicorn.run(app, host=args.host, port=args.port, reload=False)
