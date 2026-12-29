"""Step 4: FastAPI webhook server for automated GitHub pull request code reviews."""

import hashlib
import hmac
import json
import logging
import os

import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from google.genai import errors

from github_client import (
    _describe_http_error,
    fetch_pr_files,
    format_pr_changes,
    post_pr_comment,
    validate_repo,
)
from reviewer import (
    CONNECTION_ERRORS,
    DEFAULT_MODEL,
    _describe_gemini_error,
    format_review_comment,
    review_diff,
)

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("pr_review_webhook")

SUPPORTED_ACTIONS = {"opened", "reopened", "synchronize"}
TRUSTED_AUTHOR_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}

app = FastAPI(title="AI Code Review Assistant")


def parse_allowed_repos(raw_value: str) -> set[str]:
    """Parse comma-separated ALLOWED_REPOS into lowercase 'owner/repo' entries."""
    allowed: set[str] = set()
    for item in raw_value.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        allowed.add(validate_repo(cleaned).lower())
    return allowed


def verify_signature(
    raw_body: bytes,
    signature_header: str | None,
    secret: str,
) -> bool:
    """Verify GitHub's X-Hub-Signature-256 header using HMAC-SHA256 in constant time."""
    if not secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    digest = hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    expected = f"sha256={digest}"
    return hmac.compare_digest(expected, signature_header)


def process_pr_review(
    repo: str,
    pr_number: int,
    github_token: str,
    gemini_api_key: str,
    model: str,
    delivery_id: str,
    fallback_model: str | None = None,
) -> None:
    """Run the full PR review pipeline synchronously inside FastAPI's background threadpool."""
    logger.info("Starting review for %s#%d (delivery=%s)", repo, pr_number, delivery_id)
    try:
        files = fetch_pr_files(repo, pr_number, token=github_token)
        if not files or all(not item.get("patch") for item in files):
            logger.info("No reviewable text diffs in %s#%d; skipping.", repo, pr_number)
            return

        diff_text = format_pr_changes(files)
        review_text, was_truncated, used_model = review_diff(
            diff_text,
            api_key=gemini_api_key,
            model=model,
            fallback_model=fallback_model,
        )
        comment_body = format_review_comment(
            review_text,
            model=used_model,
            was_truncated=was_truncated,
        )
        comment = post_pr_comment(
            repo,
            pr_number,
            body=comment_body,
            token=github_token,
        )
        logger.info(
            "Posted review for %s#%d (delivery=%s, model=%s): %s",
            repo,
            pr_number,
            delivery_id,
            used_model,
            comment.get("html_url", "<url unavailable>"),
        )
    except httpx.HTTPStatusError as exc:
        logger.error(
            "GitHub API error for %s#%d (delivery=%s): %s",
            repo,
            pr_number,
            delivery_id,
            _describe_http_error(exc),
        )
    except errors.APIError as exc:
        logger.error(
            "Gemini API error for %s#%d (delivery=%s): %s",
            repo,
            pr_number,
            delivery_id,
            _describe_gemini_error(exc, model, fallback_model=fallback_model),
        )
    except CONNECTION_ERRORS as exc:
        logger.error(
            "Network error for %s#%d (delivery=%s): %s",
            repo,
            pr_number,
            delivery_id,
            exc,
        )
    except Exception:
        logger.exception(
            "Unexpected error reviewing %s#%d (delivery=%s)",
            repo,
            pr_number,
            delivery_id,
        )


@app.get("/health")
def health() -> dict[str, str]:
    """Simple health check for local tests, tunnels, and hosting platforms."""
    return {"status": "ok"}


@app.post("/webhook")
async def github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
) -> JSONResponse:
    """Verify a GitHub webhook delivery and queue PR reviews in the background."""
    raw_body = await request.body()

    webhook_secret = os.getenv("GITHUB_WEBHOOK_SECRET", "").strip()
    if not webhook_secret:
        raise HTTPException(
            status_code=500,
            detail="Server missing GITHUB_WEBHOOK_SECRET configuration.",
        )

    signature = request.headers.get("X-Hub-Signature-256")
    if not verify_signature(raw_body, signature, webhook_secret):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing X-Hub-Signature-256 header.",
        )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Webhook payload must be a JSON object.")

    event = request.headers.get("X-GitHub-Event", "").strip()
    delivery_id = request.headers.get("X-GitHub-Delivery", "").strip() or "unknown"

    if event == "ping":
        return JSONResponse(status_code=200, content={"status": "pong"})
    if event != "pull_request":
        return JSONResponse(status_code=200, content={"status": "ignored", "event": event})

    action = payload.get("action")
    if action not in SUPPORTED_ACTIONS:
        return JSONResponse(status_code=200, content={"status": "ignored", "action": action})

    repository = payload.get("repository") or {}
    pull_request = payload.get("pull_request") or {}
    raw_repo = repository.get("full_name", "")
    pr_number = pull_request.get("number")

    if not isinstance(raw_repo, str) or not isinstance(pr_number, int) or isinstance(pr_number, bool) or pr_number < 1:
        raise HTTPException(status_code=400, detail="Missing or invalid repository/PR fields.")

    try:
        repo = validate_repo(raw_repo)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    raw_allowed_repos = os.getenv("ALLOWED_REPOS", "").strip()
    try:
        allowed_repos = parse_allowed_repos(raw_allowed_repos)
    except ValueError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Server has invalid ALLOWED_REPOS configuration: {exc}",
        ) from exc

    if not allowed_repos:
        raise HTTPException(
            status_code=500,
            detail="Server missing ALLOWED_REPOS configuration.",
        )

    if repo.lower() not in allowed_repos:
        logger.warning(
            "Rejected webhook for non-allowed repo %s (delivery=%s)",
            repo,
            delivery_id,
        )
        raise HTTPException(
            status_code=403,
            detail="Repository is not in ALLOWED_REPOS.",
        )

    author_association = str(pull_request.get("author_association") or "").strip().upper()
    if author_association not in TRUSTED_AUTHOR_ASSOCIATIONS:
        logger.info(
            "Ignored PR %s#%d from untrusted author_association=%s (delivery=%s)",
            repo,
            pr_number,
            author_association or "missing",
            delivery_id,
        )
        return JSONResponse(
            status_code=200,
            content={
                "status": "ignored",
                "reason": "untrusted_author",
                "author_association": author_association or "missing",
            },
        )

    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    fallback_model = os.getenv("GEMINI_FALLBACK_MODEL", "").strip() or None

    if not github_token or not gemini_api_key:
        raise HTTPException(
            status_code=500,
            detail="Server missing GITHUB_TOKEN or GEMINI_API_KEY configuration.",
        )

    background_tasks.add_task(
        process_pr_review,
        repo=repo,
        pr_number=pr_number,
        github_token=github_token,
        gemini_api_key=gemini_api_key,
        model=model,
        delivery_id=delivery_id,
        fallback_model=fallback_model,
    )

    return JSONResponse(
        status_code=202,
        content={
            "status": "accepted",
            "repo": repo,
            "pr_number": pr_number,
            "action": action,
            "delivery_id": delivery_id,
        },
    )
