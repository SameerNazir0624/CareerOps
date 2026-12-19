"""Database tables shared by SQLite local development and PostgreSQL hosting."""

from sqlalchemy import Boolean, CheckConstraint, Column, Float, ForeignKey, Integer, LargeBinary, MetaData, String, Table, Text, UniqueConstraint, false, true

metadata = MetaData()
candidate_profiles = Table("candidate_profiles", metadata,
    Column("id", Integer, primary_key=True), Column("display_name", String(160), nullable=False, server_default=""))
candidate_facts = Table("candidate_facts", metadata,
    Column("id", Integer, primary_key=True), Column("profile_id", ForeignKey("candidate_profiles.id")),
    Column("fact_key", String(80), nullable=False), Column("fact_value", Text, nullable=False),
    Column("source", String(120), nullable=False), Column("verification_status", String(20), nullable=False),
    Column("updated_at", String(40), nullable=False),
    CheckConstraint("verification_status IN ('unverified','verified','contradictory')"),
    UniqueConstraint("profile_id", "fact_key", name="uq_candidate_fact"))
evidence = Table("evidence", metadata,
    Column("id", Integer, primary_key=True), Column("fact_id", ForeignKey("candidate_facts.id", ondelete="CASCADE")),
    Column("evidence_type", String(80), nullable=False), Column("description", Text, nullable=False), Column("source_ref", Text))
companies = Table("companies", metadata,
    Column("id", Integer, primary_key=True), Column("name", String(200), nullable=False, unique=True), Column("website", Text))
ats_boards = Table("ats_boards", metadata,
    Column("id", Integer, primary_key=True), Column("provider", String(40), nullable=False), Column("board_id", String(200), nullable=False),
    Column("company_id", ForeignKey("companies.id", ondelete="CASCADE"), nullable=False), Column("careers_url", Text, nullable=False),
    Column("identifier_source_url", Text, nullable=False), Column("region", String(20), nullable=False, server_default="global"),
    Column("active", Boolean, nullable=False, server_default=true()), UniqueConstraint("provider", "board_id", "region", name="uq_ats_board"))
jobs = Table("jobs", metadata,
    Column("id", Integer, primary_key=True), Column("company_id", ForeignKey("companies.id"), nullable=False),
    Column("external_id", String(300), nullable=False), Column("title", String(500), nullable=False),
    Column("location", Text, nullable=False, server_default="Unknown"), Column("department", Text, nullable=False, server_default=""),
    Column("employment_type", String(160), nullable=False, server_default="Unknown"), Column("experience", Text, nullable=False, server_default="Unknown"),
    Column("description", Text, nullable=False, server_default=""), Column("description_html", Text, nullable=False, server_default=""),
    Column("posting_url", Text, nullable=False), Column("posted_at", String(80), nullable=False, server_default=""),
    Column("expires_at", String(80)), Column("source_kind", String(20), nullable=False),
    Column("source_provider", String(40), nullable=False, server_default="fixture"), Column("source_board_id", String(200), nullable=False, server_default=""),
    Column("source_url", Text, nullable=False, server_default=""), Column("fetched_at", String(40), nullable=False, server_default=""),
    Column("status", String(20), nullable=False, server_default="open"), Column("saved", Boolean, nullable=False, server_default=false()),
    Column("dismissed", Boolean, nullable=False, server_default=false()),
    CheckConstraint("source_kind IN ('fixture','live')"), CheckConstraint("status IN ('open','expired','closed')"),
    UniqueConstraint("company_id", "external_id", name="uq_job_external_id"))
job_sources = Table("job_sources", metadata,
    Column("id", Integer, primary_key=True), Column("job_id", ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False),
    Column("source_name", String(120), nullable=False), Column("source_url", Text, nullable=False), Column("fetched_at", String(40), nullable=False))
job_matches = Table("job_matches", metadata,
    Column("id", Integer, primary_key=True), Column("job_id", ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, unique=True),
    Column("score", Integer, nullable=False), Column("explanation", Text, nullable=False), Column("evaluated_at", String(40), nullable=False),
    CheckConstraint("score BETWEEN 0 AND 100"))
applications = Table("applications", metadata,
    Column("id", Integer, primary_key=True), Column("job_id", ForeignKey("jobs.id"), nullable=False),
    Column("status", String(20), nullable=False), Column("applied_at", String(40)), Column("last_activity_at", String(40), nullable=False),
    Column("idempotency_key", String(300), unique=True), CheckConstraint("status IN ('prepared','submitted','interview','offer','rejected','withdrawn')"))
application_events = Table("application_events", metadata,
    Column("id", Integer, primary_key=True), Column("application_id", ForeignKey("applications.id", ondelete="CASCADE"), nullable=False),
    Column("event_type", String(80), nullable=False), Column("detail", Text, nullable=False), Column("created_at", String(40), nullable=False))
application_answers = Table("application_answers", metadata,
    Column("id", Integer, primary_key=True), Column("application_id", ForeignKey("applications.id", ondelete="CASCADE"), nullable=False),
    Column("question", Text, nullable=False), Column("answer", Text, nullable=False), Column("evidence_ids", Text, nullable=False, server_default="[]"),
    Column("verified", Boolean, nullable=False, server_default=false()))
pending_tasks = Table("pending_tasks", metadata,
    Column("id", Integer, primary_key=True), Column("application_id", ForeignKey("applications.id")), Column("title", Text, nullable=False),
    Column("description", Text, nullable=False), Column("status", String(20), nullable=False, server_default="pending"),
    Column("created_at", String(40), nullable=False), Column("resolved_at", String(40)), Column("workflow_id", ForeignKey("application_workflows.id")),
    CheckConstraint("status IN ('pending','resolved')"))
approvals = Table("approvals", metadata,
    Column("id", Integer, primary_key=True), Column("task_id", ForeignKey("pending_tasks.id")), Column("approval_type", String(80), nullable=False),
    Column("status", String(20), nullable=False, server_default="pending"), Column("created_at", String(40), nullable=False),
    CheckConstraint("status IN ('pending','approved','rejected')"))
referral_contacts = Table("referral_contacts", metadata,
    Column("id", Integer, primary_key=True), Column("company_id", ForeignKey("companies.id")), Column("name", String(200)),
    Column("role", String(200)), Column("source_url", Text), Column("consent_status", String(40), nullable=False, server_default="unknown"))
follow_ups = Table("follow_ups", metadata,
    Column("id", Integer, primary_key=True), Column("application_id", ForeignKey("applications.id"), nullable=False),
    Column("due_at", String(40), nullable=False), Column("note", Text, nullable=False), Column("status", String(20), nullable=False, server_default="pending"),
    CheckConstraint("status IN ('pending','done','cancelled')"))
provider_usage = Table("provider_usage", metadata,
    Column("id", Integer, primary_key=True), Column("provider", String(80), nullable=False), Column("model", String(200), nullable=False),
    Column("request_count", Integer, nullable=False, server_default="0"), Column("token_count", Integer, nullable=False, server_default="0"),
    Column("recorded_at", String(40), nullable=False))
ats_sync_runs = Table("ats_sync_runs", metadata,
    Column("id", Integer, primary_key=True), Column("board_id", ForeignKey("ats_boards.id", ondelete="CASCADE"), nullable=False),
    Column("status", String(20), nullable=False), Column("started_at", String(40), nullable=False), Column("finished_at", String(40)),
    Column("jobs_returned", Integer, nullable=False, server_default="0"), Column("jobs_upserted", Integer, nullable=False, server_default="0"),
    Column("duplicates", Integer, nullable=False, server_default="0"), Column("retry_count", Integer, nullable=False, server_default="0"),
    Column("error", Text), CheckConstraint("status IN ('running','success','empty','failed')"))

employer_registry = Table("employer_registry", metadata,
    Column("id", Integer, primary_key=True), Column("name", String(200), nullable=False, unique=True),
    Column("career_url", Text, nullable=False), Column("provider", String(80)), Column("board_id", String(200)),
    Column("source_provenance", Text, nullable=False), Column("source_url", Text, nullable=False),
    Column("verified_at", String(40), nullable=False), Column("integration_status", String(60), nullable=False),
    Column("last_successful_sync_at", String(40)), Column("last_sync_error", Text),
    Column("enabled", Boolean, nullable=False, server_default=false()),
    Column("registry_group", String(40), nullable=False, server_default="target"),
    Column("source_type", String(60), nullable=False, server_default="official_career_site"))

search_preferences = Table("search_preferences", metadata,
    Column("id", Integer, primary_key=True), Column("target_roles", Text, nullable=False, server_default="[]"),
    Column("locations", Text, nullable=False, server_default="[]"), Column("updated_at", String(40), nullable=False))

user_submitted_jobs = Table("user_submitted_jobs", metadata,
    Column("id", Integer, primary_key=True), Column("source_url", Text, nullable=False),
    Column("application_url", Text),
    Column("title", String(500), nullable=False), Column("company", String(200), nullable=False),
    Column("location", Text, nullable=False, server_default="Location not provided"),
    Column("description", Text, nullable=False), Column("created_at", String(40), nullable=False),
    Column("source_kind", String(40), nullable=False, server_default="linkedin_user_provided"),
    Column("saved", Boolean, nullable=False, server_default=false()), Column("dismissed", Boolean, nullable=False, server_default=false()),
    UniqueConstraint("source_url", name="uq_user_submitted_job_url"))

application_workflows = Table("application_workflows", metadata,
    Column("id", Integer, primary_key=True), Column("job_id", ForeignKey("jobs.id")),
    Column("user_job_id", ForeignKey("user_submitted_jobs.id")), Column("status", String(40), nullable=False),
    Column("draft_data", Text, nullable=False, server_default="{}"), Column("missing_fields", Text, nullable=False, server_default="[]"),
    Column("notes", Text, nullable=False, server_default=""), Column("follow_up_at", String(40)),
    Column("submission_reference", String(300)), Column("submission_evidence_url", Text),
    Column("created_at", String(40), nullable=False), Column("updated_at", String(40), nullable=False),
    Column("idempotency_key", String(300), nullable=False, unique=True),
    CheckConstraint("(job_id IS NOT NULL AND user_job_id IS NULL) OR (job_id IS NULL AND user_job_id IS NOT NULL)", name="ck_application_workflow_one_job"))

workflow_events = Table("workflow_events", metadata,
    Column("id", Integer, primary_key=True), Column("workflow_id", ForeignKey("application_workflows.id", ondelete="CASCADE"), nullable=False),
    Column("event_type", String(80), nullable=False), Column("status", String(40), nullable=False),
    Column("detail", Text, nullable=False), Column("evidence_url", Text), Column("occurred_at", String(40), nullable=False),
    Column("reported_by", String(40), nullable=False, server_default="system"),
    Column("verification_status", String(40), nullable=False, server_default="unverified"))

workflow_tasks = Table("workflow_tasks", metadata,
    Column("id", Integer, primary_key=True), Column("workflow_id", ForeignKey("application_workflows.id", ondelete="CASCADE"), nullable=False),
    Column("task_key", String(120), nullable=False), Column("title", String(300), nullable=False),
    Column("description", Text, nullable=False), Column("status", String(20), nullable=False, server_default="pending"),
    Column("created_at", String(40), nullable=False), Column("resolved_at", String(40)),
    UniqueConstraint("workflow_id", "task_key", name="uq_workflow_task_key"))

provider_usage_daily = Table("provider_usage_daily", metadata,
    Column("id", Integer, primary_key=True), Column("provider", String(80), nullable=False),
    Column("usage_date", String(10), nullable=False), Column("request_count", Integer, nullable=False, server_default="0"),
    Column("token_count", Integer, nullable=False, server_default="0"),
    UniqueConstraint("provider", "usage_date", name="uq_provider_usage_daily"))

ai_conversations = Table("ai_conversations", metadata,
    Column("id", Integer, primary_key=True), Column("owner_id", String(80), nullable=False),
    Column("title", String(160), nullable=False, server_default="New conversation"),
    Column("created_at", String(40), nullable=False), Column("updated_at", String(40), nullable=False))
ai_messages = Table("ai_messages", metadata,
    Column("id", Integer, primary_key=True), Column("conversation_id", ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False),
    Column("role", String(20), nullable=False), Column("content", Text, nullable=False), Column("created_at", String(40), nullable=False),
    CheckConstraint("role IN ('user','assistant')"))

candidate_documents = Table("candidate_documents", metadata,
    Column("id", Integer, primary_key=True), Column("owner_id", String(80), nullable=False),
    Column("version_group", String(36), nullable=False), Column("version", Integer, nullable=False),
    Column("original_filename", String(255), nullable=False), Column("category", String(40), nullable=False),
    Column("content_type", String(80), nullable=False), Column("file_size", Integer, nullable=False),
    Column("checksum", String(64), nullable=False), Column("uploaded_at", String(40), nullable=False),
    Column("is_current", Boolean, nullable=False, server_default=true()), Column("is_primary", Boolean, nullable=False, server_default=false()),
    Column("content", LargeBinary, nullable=False),
    UniqueConstraint("owner_id", "checksum", name="uq_candidate_document_owner_checksum"),
    UniqueConstraint("owner_id", "version_group", "version", name="uq_candidate_document_version"),
    CheckConstraint("category IN ('resume','cover_letter','certification','academic_record','project','portfolio','assessment','other')"))
document_processing = Table("candidate_document_processing", metadata,
    Column("id", Integer, primary_key=True), Column("document_id", ForeignKey("candidate_documents.id", ondelete="CASCADE"), nullable=False, unique=True),
    Column("status", String(40), nullable=False), Column("extraction_quality", Float), Column("page_count", Integer, nullable=False, server_default="0"),
    Column("extracted_char_count", Integer, nullable=False, server_default="0"), Column("message", String(300), nullable=False, server_default=""),
    Column("started_at", String(40), nullable=False), Column("completed_at", String(40)),
    CheckConstraint("status IN ('processing','processed','processed_low_quality','scanned_image_only','failed')"))
candidate_knowledge_facts = Table("candidate_knowledge_facts", metadata,
    Column("id", Integer, primary_key=True), Column("owner_id", String(80), nullable=False),
    Column("category", String(40), nullable=False), Column("fact_key", String(300), nullable=False),
    Column("value_json", Text, nullable=False), Column("source_document_id", ForeignKey("candidate_documents.id", ondelete="CASCADE")),
    Column("evidence_text", String(1200), nullable=False, server_default=""), Column("extraction_method", String(40), nullable=False),
    Column("confidence", Float, nullable=False), Column("review_status", String(20), nullable=False, server_default="extracted"),
    Column("created_at", String(40), nullable=False), Column("updated_at", String(40), nullable=False),
    CheckConstraint("category IN ('personal','summary','employment','skill','education','certification','project','achievement','contact')"),
    CheckConstraint("review_status IN ('extracted','verified','rejected','conflicting')"),
    CheckConstraint("confidence >= 0 AND confidence <= 1"))
candidate_fact_conflicts = Table("candidate_fact_conflicts", metadata,
    Column("id", Integer, primary_key=True), Column("owner_id", String(80), nullable=False),
    Column("fact_key", String(300), nullable=False), Column("category", String(40), nullable=False),
    Column("status", String(20), nullable=False, server_default="unresolved"), Column("resolution_fact_id", Integer),
    Column("resolution_note", String(1200), nullable=False, server_default=""),
    Column("created_at", String(40), nullable=False), Column("resolved_at", String(40)),
    CheckConstraint("status IN ('unresolved','resolved')"))
candidate_conflict_facts = Table("candidate_conflict_facts", metadata,
    Column("conflict_id", ForeignKey("candidate_fact_conflicts.id", ondelete="CASCADE"), primary_key=True),
    Column("fact_id", ForeignKey("candidate_knowledge_facts.id", ondelete="CASCADE"), primary_key=True))
career_preferences = Table("career_preferences", metadata,
    Column("id", Integer, primary_key=True), Column("owner_id", String(80), nullable=False, unique=True),
    Column("preferences_json", Text, nullable=False), Column("updated_at", String(40), nullable=False))
