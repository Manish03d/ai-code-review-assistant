"""Step 1: Fetch changed files and diffs from a GitHub pull request."""

import os
import sys

import httpx
from dotenv import load_dotenv

GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
REQUEST_TIMEOUT = 15.0
MAX_COMMENT_CHARS = 65_000


def _build_headers(token: str | None) -> dict[str, str]:
    """Build HTTP headers recommended by the GitHub REST API."""
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": "ai-code-review-assistant",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def validate_repo(repo: str) -> str:
    """Validate that repo uses the 'owner/repo' format."""
    cleaned = repo.strip()
    parts = cleaned.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1] or " " in cleaned:
        raise ValueError(
            f"Invalid GITHUB_REPO '{repo}'. Expected format: 'owner/repo'."
        )
    return cleaned


def fetch_pr_files(
    repo: str,
    pr_number: int,
    token: str | None = None,
) -> list[dict]:
    """Fetch all changed file objects for a GitHub pull request (handles pagination)."""
    validated_repo = validate_repo(repo)
    if pr_number < 1:
        raise ValueError(f"Invalid PR_NUMBER '{pr_number}'. Must be a positive integer.")

    url = f"{GITHUB_API_BASE}/repos/{validated_repo}/pulls/{pr_number}/files"
    headers = _build_headers(token)
    files: list[dict] = []
    page = 1

    # Reusing one httpx.Client keeps the TCP/TLS connection open across pages.
    with httpx.Client(headers=headers, timeout=REQUEST_TIMEOUT) as client:
        while True:
            response = client.get(url, params={"per_page": 100, "page": page})
            response.raise_for_status()
            batch = response.json()
            if not batch:
                break
            files.extend(batch)

            # GitHub includes a Link header with rel="next" when more pages exist.
            if "next" not in response.links:
                break
            page += 1

    return files


def format_pr_changes(files: list[dict]) -> str:
    """Format changed PR files into readable text for inspection or an LLM prompt."""
    if not files:
        return "No changed files found in this pull request."

    sections: list[str] = []
    for file_info in files:
        filename = file_info.get("filename", "<unknown>")
        status = file_info.get("status", "unknown")
        additions = file_info.get("additions", 0)
        deletions = file_info.get("deletions", 0)
        patch = file_info.get("patch")

        header = f"=== {filename} ({status}: +{additions} -{deletions}) ==="
        if not patch:
            body = "[No text diff available - binary file, empty change, or diff too large]"
        else:
            body = patch

        sections.append(f"{header}\n{body}")

    return "\n\n".join(sections)


def post_pr_comment(
    repo: str,
    pr_number: int,
    body: str,
    token: str,
) -> dict:
    """Post a top-level comment on a GitHub pull request (via the issues comments API)."""
    validated_repo = validate_repo(repo)
    if pr_number < 1:
        raise ValueError(f"Invalid PR_NUMBER '{pr_number}'. Must be a positive integer.")
    if not token or not token.strip():
        raise ValueError("Missing GITHUB_TOKEN required to post pull request comments.")
    if not body or not body.strip():
        raise ValueError("Comment body cannot be empty.")

    comment_body = body.strip()
    if len(comment_body) > MAX_COMMENT_CHARS:
        suffix = "\n\n[Review truncated to fit GitHub's comment size limit.]"
        comment_body = f"{comment_body[:MAX_COMMENT_CHARS - len(suffix)]}{suffix}"

    # Every GitHub pull request is also an issue, so PR conversation comments use /issues/{n}/comments.
    url = f"{GITHUB_API_BASE}/repos/{validated_repo}/issues/{pr_number}/comments"
    headers = _build_headers(token.strip())

    with httpx.Client(headers=headers, timeout=REQUEST_TIMEOUT) as client:
        response = client.post(url, json={"body": comment_body})
        response.raise_for_status()
        return response.json()


def _describe_http_error(error: httpx.HTTPStatusError) -> str:
    """Turn common GitHub API HTTP status codes into clear messages."""
    status_code = error.response.status_code
    if status_code == 401:
        return "GitHub returned 401 Unauthorized. Check that GITHUB_TOKEN is valid and not expired."
    if status_code == 403:
        remaining = error.response.headers.get("x-ratelimit-remaining")
        if remaining == "0":
            return "GitHub returned 403 (rate limit exceeded). Add a GITHUB_TOKEN to .env or wait for reset."
        return "GitHub returned 403 Forbidden. Check your token's repository permissions."
    if status_code == 404:
        return "GitHub returned 404 Not Found. Check GITHUB_REPO, PR_NUMBER, and token access for private repos."
    return f"GitHub API request failed with HTTP {status_code}: {error.response.text}"


def main() -> None:
    """Load config from .env, fetch the pull request diff, and print it."""
    load_dotenv()

    raw_repo = os.getenv("GITHUB_REPO", "").strip()
    raw_pr_number = os.getenv("PR_NUMBER", "").strip()
    token = os.getenv("GITHUB_TOKEN", "").strip() or None

    if not raw_repo or not raw_pr_number:
        print(
            "Missing configuration. Please set GITHUB_REPO and PR_NUMBER in your .env file "
            "(see .env.example).",
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        repo = validate_repo(raw_repo)
        pr_number = int(raw_pr_number)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(1)

    if not token:
        print(
            "Note: GITHUB_TOKEN is not set. Public repos work, but rate limits are low "
            "(60 requests/hour) and private repos will fail.\n"
        )

    try:
        files = fetch_pr_files(repo, pr_number, token=token)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(1)
    except httpx.HTTPStatusError as exc:
        print(_describe_http_error(exc), file=sys.stderr)
        sys.exit(1)
    except httpx.RequestError as exc:
        print(f"Network error while contacting GitHub: {exc}", file=sys.stderr)
        sys.exit(1)

    skipped = sum(1 for item in files if not item.get("patch"))
    print(f"Pull Request: {repo}#{pr_number}")
    print(f"Files changed: {len(files)} (no text diff: {skipped})\n")
    print(format_pr_changes(files))


if __name__ == "__main__":
    main()
