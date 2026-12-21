# Millet Mama Content Desk — Marketing Autopilot

> **Pilgrim AI Intern Challenge — Track 01: Marketing autopilot**

An end-to-end marketing content operations platform built for a 6-person millet snack startup with no dedicated marketing team. It plans, generates, validates, gets human approval for, schedules, and actually publishes brand-safe content to **Telegram** and **Email (Resend)** — with immutable revision history, safe error handling, and one-click CSV export.

- **Live App:** https://pilgrim-marketing-autopilot.onrender.com
- **Repository:** https://github.com/Pavanreddy-web/pilgrim-marketing-autopilot
- **Telegram Bot:** `@millet_mama_pavan_bot`

---

## Features

- **Structured Content Planning:** Seeded with 5 content pillars, 30 topics, and 8 product SKUs (e.g., `MM-FMX-04`, `MM-JPF-02`).
- **LLM Draft Generation:** Generates channel-specific drafts (Telegram & Email) grounded in topic, pillar, and product context via **Groq** (`openai/gpt-oss-20b`).
- **Automated Brand-Safety Validation:** Checks every draft before it can be approved and surfaces findings directly in the review UI.
- **Immutable Revisions & Approval Gate:** Editing a draft always creates a new revision and clears prior approval, ensuring only the approved current revision can be published.
- **Background Scheduler & Safe Publishing:** Dedicated worker processes scheduled and immediate publish jobs, logs every attempt (HTTP status, provider receipt ID, or sanitized error), and marks unexpected failures as `ambiguous` instead of blindly double-posting.
- **Real Third-Party Integrations:**
  - **Telegram Bot API** (`@millet_mama_pavan_bot`) — live delivery with message ID receipts.
  - **Resend Email API** — live delivery with provider ID receipts.
- **One-Click CSV Export:** Export the full content ledger (`content_id`, `topic_id`, `channel`, `status`, `revision`, `subject`, `body`, `product_skus`) straight from the dashboard.
- **Automated Tests:** 77 passing `pytest` tests covering API routes, revisions, validation, worker error handling, and provider adapters.

---

## Tech Stack

- **Backend:** Python 3.11, FastAPI, Uvicorn
- **Database & Migrations:** SQLite with Alembic (`0001_initial_schema` → `0004_publish_revision_link`)
- **LLM Generation:** Groq API (`openai/gpt-oss-20b`)
- **Publishing Providers:** Telegram Bot API, Resend API
- **Deployment:** Docker on Render (`render.yaml` Blueprint)
- **Testing:** `pytest`

---

## Local Setup

```bash
git clone [https://github.com/Pavanreddy-web/pilgrim-marketing-autopilot.git](https://github.com/Pavanreddy-web/pilgrim-marketing-autopilot.git)
cd pilgrim-marketing-autopilot

python -m venv .venv
source .venv/bin/activate   # On Windows: .venv\Scripts\activate
pip install -e .
