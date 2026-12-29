# AI Code Review Assistant

A FastAPI webhook service that listens for GitHub pull request events, fetches the changed diff via the GitHub REST API, reviews it for bugs and security issues using the Google Gemini API (free tier), and posts the review back as a pull request comment.

## How It Works

```mermaid
flowchart LR
    GH["GitHub PR Event (opened / reopened / synchronize)"] --> WH["FastAPI POST /webhook"]
    WH --> SIG["Verify X-Hub-Signature-256 (HMAC-SHA256)"]
    SIG -->|Valid| GUARD["Check ALLOWED_REPOS & trusted PR author"]
    SIG -->|Invalid| REJ["Return 401 Unauthorized"]
    GUARD -->|Allowed| ACK["Return 202 Accepted immediately"]
    GUARD -->|Not allowed repo| FORB["Return 403 Forbidden"]
    GUARD -->|Untrusted author| IGN["Return 200 Ignored"]
    ACK --> BG["BackgroundTasks (threadpool)"]
    BG --> DIFF["Fetch PR files & patches (GitHub API)"]
    DIFF --> LLM["Gemini review (up to 4 attempts on 429/503/network)"]
    LLM --> CMT["Post PR comment (/issues/{n}/comments)"]
```
![AI review posted on a pull request](demo.png)

## Features

- **Structured PR diff fetching (`github_client.py`):** Uses `GET /repos/{owner}/{repo}/pulls/{pr_number}/files` with HTTP `Link`-header pagination, skips files with no text `patch` (binary/empty/oversized diffs), and reuses a single `httpx.Client` connection across pages.
- **Focused AI review (`reviewer.py`):** Uses the `google-genai` SDK (default `gemini-3.5-flash`, configurable via `GEMINI_MODEL`) with a system prompt focused on real bugs and security issues while treating diff content as untrusted data. Caps diffs at `60,000` characters.
- **Controlled retries and fallback (`reviewer.py`):** Disables the SDK's hidden default retry loop (`HttpRetryOptions(attempts=1)`) and implements explicit retries (**maximum 4 attempts**) with exponential backoff (`1s`, `2s`, `4s` + jitter) only for Gemini `429`, `503`, and connection/timeout errors. If all 4 attempts fail and `GEMINI_FALLBACK_MODEL` is set (and different from the primary), it retries with the fallback model and records whichever model actually generated the comment. Permanent errors (`400`, `401`, `403`, `404`) fail fast.
- **PR comment posting (`github_client.py`):** Posts Markdown reviews via `POST /repos/{owner}/{repo}/issues/{pr_number}/comments` and truncates comments under GitHub's size limit (`65,000` chars).
- **Secure webhook server (`main.py`):** Verifies `X-Hub-Signature-256` against the **raw request bytes** using constant-time `hmac.compare_digest`, fails closed (`500`) if required secrets or `ALLOWED_REPOS` are missing/invalid, rejects non-allowlisted repositories (`403`), ignores PRs unless `author_association` is `OWNER`, `MEMBER`, or `COLLABORATOR`, handles `ping`, ignores unrelated events/actions, and runs reviews synchronously inside FastAPI `BackgroundTasks` so GitHub receives `202 Accepted` before timing out.

## Project Structure

| File | Purpose |
|---|---|
| `github_client.py` | Fetches paginated PR diffs and posts PR comments via the GitHub REST API. |
| `reviewer.py` | Calls Gemini with explicit 4-attempt retry logic, formats Markdown reviews, and runs the CLI review-and-post flow. |
| `main.py` | FastAPI app exposing `GET /health` and `POST /webhook`. |
| `requirements.txt` | Pinned Python dependencies. |
| `.env.example` | Safe template of required environment variables (no real secrets). |
| `.gitignore` | Blocks `.env`, `.env.*` (except `.env.example`), `.venv/`, and cache/editor files. |
| `eval/cases/` | 10 small Python fixtures, each with one planted bug or security vulnerability. |
| `eval/results.md` | Recorded evaluation results from real GitHub PR runs. |

## Local Setup (Windows PowerShell)

### 1. Create the virtual environment and install dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

*(If `python` points to the Microsoft Store stub on Windows, call your installed Python 3.12 executable directly when creating `.venv`.)*

### 2. Configure environment variables

Copy `.env.example` to `.env` and fill in your values:

```powershell
Copy-Item .env.example .env
```

| Variable | Required | Description |
|---|---|---|
| `GITHUB_TOKEN` | Yes (Step 3+ / private repos) | Fine-grained GitHub PAT with **Pull requests: Read and write** (or **Issues: Read and write** for commenting). |
| `GITHUB_REPO` | CLI only | Target repo in `owner/repo` format (used by `github_client.py` and `reviewer.py`). |
| `PR_NUMBER` | CLI only | Pull request number to inspect/review via CLI. |
| `GEMINI_API_KEY` | Yes (Step 2+) | Free-tier API key from [Google AI Studio](https://aistudio.google.com/apikey). |
| `GEMINI_MODEL` | No | Model override (default: `gemini-3.5-flash`). |
| `GEMINI_FALLBACK_MODEL` | No | Optional fallback model (e.g. `gemini-3.5-flash-lite`) used if the primary model fails all 4 retry attempts. The posted comment names the model that actually wrote the review. |
| `GITHUB_WEBHOOK_SECRET` | Yes (webhook) | Secret used to verify `X-Hub-Signature-256`. Generate with `.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"`. |
| `ALLOWED_REPOS` | Yes (webhook) | Comma-separated `owner/repo` allowlist (case-insensitive), e.g. `Manish03d/review-test`. Webhook fails closed (`500`) if unset or invalid and rejects other repos with `403`. |

Before your first Git commit, confirm `.env` is ignored:

```powershell
git check-ignore -v .env
```

## Usage

### Run manually from the CLI

1. Fetch and print a PR diff only:
   ```powershell
   .\.venv\Scripts\python.exe github_client.py
   ```
2. Fetch, review with Gemini (with retries), print, and post the review comment:
   ```powershell
   .\.venv\Scripts\python.exe reviewer.py
   ```

### Run the webhook server locally

Start FastAPI:

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Health check:

```powershell
curl.exe http://127.0.0.1:8000/health
```

To expose localhost during testing with Cloudflare Quick Tunnel (free, no account required):

```powershell
winget install --id Cloudflare.cloudflared
cloudflared tunnel --url http://127.0.0.1:8000
```

Then in your GitHub repo go to **Settings → Webhooks → Add webhook**:

- **Payload URL:** `https://<your-tunnel-url>.trycloudflare.com/webhook`
- **Content type:** `application/json`
- **Secret:** exact value of `GITHUB_WEBHOOK_SECRET` in `.env`
- **Events:** **Let me select individual events** → **Pull requests**

## Evaluation Results

Tested on 10 small Python pull requests (see [`eval/results.md`](eval/results.md) and [`eval/cases/`](eval/cases/)):

**Model tested:** `gemini-3.5-flash`

| PR | Planted bug | Result | False positives |
|---|---|---|---|
| [#2](https://github.com/Manish03d/review-test/pull/2) | SQL injection | Caught | 0 |
| [#3](https://github.com/Manish03d/review-test/pull/3) | Hardcoded secret | Caught | 0 |
| [#4](https://github.com/Manish03d/review-test/pull/4) | Command injection | Caught | 0 |
| [#5](https://github.com/Manish03d/review-test/pull/5) | Path traversal | Caught | 0 |
| [#6](https://github.com/Manish03d/review-test/pull/6) | Unsafe pickle | Caught | 0 |
| [#7](https://github.com/Manish03d/review-test/pull/7) | Empty list crash | Caught | 0 |
| [#8](https://github.com/Manish03d/review-test/pull/8) | Mutable default argument | Caught | 0 |
| [#9](https://github.com/Manish03d/review-test/pull/9) | Off-by-one | Caught | 0 |
| [#10](https://github.com/Manish03d/review-test/pull/10) | Race condition | Caught | 0 |
| [#11](https://github.com/Manish03d/review-test/pull/11) | Late-binding closure | Caught | 0 |

**Caught: 10/10. Partial: 0. Missed: 0.**

> **Note:** Case 2 first contained accidental errors (a typo, a missing bracket, and `timeout=0`). The reviewer reported them correctly. After fixing the file and re-running, the test was recorded above.

## Limitations

- **Small single-file evaluation:** Each test PR is a small file with one planted bug, so this does not measure performance on large real projects.
- **Diff and comment caps:** Diffs are truncated at `60,000` characters before being sent to Gemini, and GitHub comments are truncated at `65,000` characters. Files without a text `patch` (binary or oversized diffs) are skipped.
- **In-process background work:** Reviews run inside FastAPI `BackgroundTasks`; if the server restarts mid-review, that job is lost. There is no `X-GitHub-Delivery` deduplication queue yet.
- **Free-tier constraints:** On the Gemini API free tier, inputs may be reviewed/used to improve Google's products — do not send private, proprietary, or sensitive code.

## Security Notes

- Keep all tokens and secrets in `.env` (locally) or your hosting provider's secret environment variables (when deployed); never commit `.env`.
- Use a fine-grained GitHub token scoped only to your repository with the minimum required permission (**Pull requests: Read and write**) and an expiration date.
- Always configure a strong `GITHUB_WEBHOOK_SECRET`; `/webhook` rejects missing or invalid signatures with `401` and refuses to run with `500` if the secret is unset.
- Set `ALLOWED_REPOS` to only your own `owner/repo` entries so even a leaked webhook secret cannot trigger reviews on unauthorized repositories (`403`).
- Only PRs whose `author_association` is `OWNER`, `MEMBER`, or `COLLABORATOR` are reviewed; PRs from `CONTRIBUTOR`, `FIRST_TIME_CONTRIBUTOR`, or `NONE` are ignored so strangers cannot consume your Gemini quota on public repos.
