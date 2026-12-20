# Connections Integration Design (GitHub & LinkedIn)

This document defines the planned **Connections** architecture for CareerOps. No external apps have been registered and no scraping or browser automation is used.

## 1. GitHub Integration (Minimum-Privilege GitHub App)

- **Mechanism:** GitHub App with OAuth user-to-server authorization (minimum permissions).
- **Permissions:**
  - Public profile and public repositories can be read without requesting broad private-repository access.
  - If private repositories are needed, access is **optional** and restricted strictly to **explicitly selected repositories** (`Repository selection: Only select repositories`).
  - **Repository permissions:** `Contents: Read-only` and `Metadata: Read-only`.
  - **Account permissions:** `Email addresses: Read-only` (optional).
  - **Explicitly excluded:** No write access, no administration, no deletion, no issue/PR creation, and no webhook permissions.
- **Imported Data & Provenance:**
  - Profile bio/username, public repository names, primary languages, repository descriptions, and selected `README.md` excerpts.
  - Stored in `candidate_knowledge_facts` with `review_status='extracted'`, `extraction_method='github_api'`, source URL, and sync timestamp. Facts remain unverified until candidate confirmation.

## 2. LinkedIn Integration (Official OpenID Connect + Manual Fallback)

- **Mechanism:** Official **Sign In with LinkedIn using OpenID Connect** (`openid`, `profile`, `email` scopes).
- **API Limitations (explicitly disclosed):**
  - Standard OpenID Connect provides only basic identity fields (`sub`, `name`, `given_name`, `family_name`, `picture`, `email`).
  - Broader member-profile data (work history, skills, endorsements, education) requires restricted LinkedIn partner/member-profile API approval and is **not** available through standard self-serve apps.
  - **Prohibited:** No scraping LinkedIn pages, no automated login, no session-cookie reuse, no crawling connections, no automated messaging, and no automated Easy Apply.
- **Safe Fallback:**
  - Manual LinkedIn profile URL + candidate-transcribed/pasted summary/roles/skills import with explicit candidate review before verification.

## 3. Connections Page & Token Security

- **Connections UI:**
  - Displays each provider (`GitHub`, `LinkedIn`) with `Connected` / `Disconnected` status, granted permissions/scopes, `Last sync` timestamp, list of imported facts (linked to review), and `Sync now` / `Disconnect & Revoke` controls.
- **Token Security:**
  - OAuth/App access and refresh tokens are stored **server-side only** in PostgreSQL/SQLite, **encrypted at rest** (e.g., Fernet/AES-GCM with a server-side encryption key).
  - Tokens are **never** returned in API responses, stored in `localStorage`/`sessionStorage`, or included in frontend bundles.
  - Disconnecting revokes the provider token (where supported) and deletes the server-side encrypted token record while preserving user-reviewed facts.
