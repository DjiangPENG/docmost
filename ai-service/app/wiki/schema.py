WIKI_TABLES = (
    "wiki_source_pages",
    "wiki_pages",
    "wiki_items",
    "wiki_citations",
    "wiki_links",
    "wiki_revisions",
)

WIKI_AUTO_MAINTENANCE_TABLES = (
    "wiki_pending_changes",
    "wiki_jobs",
    "wiki_cycles",
    "wiki_topics",
)

WIKI_AUTO_MAINTENANCE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS wiki_pending_changes (
    id bigserial PRIMARY KEY,
    workspace_id text NOT NULL DEFAULT '',
    space_id text NOT NULL DEFAULT '',
    source_page_id text NOT NULL,
    change_type text NOT NULL,
    source_title text NOT NULL DEFAULT '',
    source_category text NOT NULL DEFAULT '',
    content_hash text NOT NULL DEFAULT '',
    fingerprint text NOT NULL DEFAULT '',
    dedupe_key text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    pause_reason text NOT NULL DEFAULT '',
    attempts integer NOT NULL DEFAULT 0,
    available_at double precision NOT NULL DEFAULT 0,
    claimed_at double precision,
    claimed_by text NOT NULL DEFAULT '',
    last_error text NOT NULL DEFAULT '',
    created_at double precision NOT NULL DEFAULT 0,
    updated_at double precision NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_wiki_pending_changes_active
    ON wiki_pending_changes (dedupe_key)
    WHERE status IN ('pending', 'applying', 'failed', 'paused');
CREATE INDEX IF NOT EXISTS idx_wiki_pending_changes_status_available
    ON wiki_pending_changes (status, available_at);
CREATE INDEX IF NOT EXISTS idx_wiki_pending_changes_source_created
    ON wiki_pending_changes (source_page_id, created_at);
CREATE TABLE IF NOT EXISTS wiki_jobs (
    id bigserial PRIMARY KEY,
    job_key text NOT NULL,
    job_type text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    pause_reason text NOT NULL DEFAULT '',
    cycle_id text NOT NULL DEFAULT '',
    pending_change_id bigint,
    source_page_id text NOT NULL DEFAULT '',
    input_fingerprint text NOT NULL DEFAULT '',
    prompt_version text NOT NULL DEFAULT '',
    prompt_hash text NOT NULL DEFAULT '',
    attempts integer NOT NULL DEFAULT 0,
    available_at double precision NOT NULL DEFAULT 0,
    claimed_at double precision,
    claimed_by text NOT NULL DEFAULT '',
    result_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    last_error text NOT NULL DEFAULT '',
    created_at double precision NOT NULL DEFAULT 0,
    updated_at double precision NOT NULL DEFAULT 0,
    finished_at double precision
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_wiki_jobs_active
    ON wiki_jobs (job_key)
    WHERE status IN ('pending', 'applying', 'failed', 'paused');
CREATE INDEX IF NOT EXISTS idx_wiki_jobs_status_available
    ON wiki_jobs (status, available_at);
CREATE INDEX IF NOT EXISTS idx_wiki_jobs_type_status_updated
    ON wiki_jobs (job_type, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_wiki_jobs_fingerprint
    ON wiki_jobs (input_fingerprint);
CREATE TABLE IF NOT EXISTS wiki_cycles (
    id bigserial PRIMARY KEY,
    cycle_id text NOT NULL UNIQUE,
    trigger text NOT NULL,
    actor text NOT NULL DEFAULT '',
    status text NOT NULL DEFAULT 'running',
    started_at double precision NOT NULL DEFAULT 0,
    finished_at double precision,
    llm_calls integer NOT NULL DEFAULT 0,
    llm_tokens integer NOT NULL DEFAULT 0,
    budget_max_calls integer NOT NULL DEFAULT 0,
    budget_max_tokens integer NOT NULL DEFAULT 0,
    budget_exhausted boolean NOT NULL DEFAULT false,
    report jsonb NOT NULL DEFAULT '{}'::jsonb,
    error text NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wiki_cycles_started
    ON wiki_cycles (started_at DESC);
CREATE INDEX IF NOT EXISTS idx_wiki_cycles_status_started
    ON wiki_cycles (status, started_at);
CREATE TABLE IF NOT EXISTS wiki_topics (
    id bigserial PRIMARY KEY,
    topic_key text NOT NULL UNIQUE,
    topic_type text NOT NULL,
    title text NOT NULL,
    normalized_title text NOT NULL DEFAULT '',
    aliases jsonb NOT NULL DEFAULT '[]'::jsonb,
    status text NOT NULL DEFAULT 'discovered',
    input_fingerprint text NOT NULL DEFAULT '',
    prompt_version text NOT NULL DEFAULT '',
    prompt_hash text NOT NULL DEFAULT '',
    source_fingerprints jsonb NOT NULL DEFAULT '[]'::jsonb,
    wiki_page_slug text NOT NULL DEFAULT '',
    last_error text NOT NULL DEFAULT '',
    created_at double precision NOT NULL DEFAULT 0,
    updated_at double precision NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_wiki_topics_type_title
    ON wiki_topics (topic_type, normalized_title);
CREATE INDEX IF NOT EXISTS idx_wiki_topics_normalized_title
    ON wiki_topics (normalized_title);
CREATE INDEX IF NOT EXISTS idx_wiki_topics_status
    ON wiki_topics (status);
"""

WIKI_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS wiki_source_pages (
    page_id text PRIMARY KEY,
    workspace_id text NOT NULL DEFAULT '',
    space_id text NOT NULL DEFAULT '',
    space_slug text NOT NULL DEFAULT '',
    title text NOT NULL DEFAULT '',
    slug_id text NOT NULL DEFAULT '',
    content_hash text NOT NULL DEFAULT '',
    source_updated_at double precision NOT NULL DEFAULT 0,
    category text NOT NULL DEFAULT 'uncategorized',
    processed_hash text NOT NULL DEFAULT '',
    processed_at double precision,
    synced_at double precision NOT NULL DEFAULT 0,
    created_at double precision NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS wiki_pages (
    id text PRIMARY KEY,
    page_type text NOT NULL,
    slug text NOT NULL,
    title text NOT NULL,
    status text NOT NULL DEFAULT 'draft',
    summary text NOT NULL DEFAULT '',
    source_page_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
    meta jsonb NOT NULL DEFAULT '{}'::jsonb,
    prompt_version text NOT NULL DEFAULT '',
    revision integer NOT NULL DEFAULT 1,
    human_edited boolean NOT NULL DEFAULT false,
    human_conflict boolean NOT NULL DEFAULT false,
    docmost_page_id text NOT NULL DEFAULT '',
    docmost_slug_id text NOT NULL DEFAULT '',
    docmost_space_id text NOT NULL DEFAULT '',
    approved_content_hash text NOT NULL DEFAULT '',
    approved_at double precision,
    approved_by text NOT NULL DEFAULT '',
    published_content_hash text NOT NULL DEFAULT '',
    published_at double precision,
    created_at double precision NOT NULL DEFAULT 0,
    updated_at double precision NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS wiki_items (
    wiki_page_id text NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    item_id text NOT NULL,
    position integer NOT NULL DEFAULT 0,
    section text NOT NULL DEFAULT '',
    text text NOT NULL DEFAULT '',
    side text NOT NULL DEFAULT '',
    conflict_group text NOT NULL DEFAULT '',
    PRIMARY KEY (wiki_page_id, item_id)
);
CREATE TABLE IF NOT EXISTS wiki_citations (
    id text PRIMARY KEY,
    wiki_page_id text NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    item_id text NOT NULL DEFAULT '',
    position integer NOT NULL DEFAULT 0,
    source_page_id text NOT NULL DEFAULT '',
    section text NOT NULL DEFAULT '',
    quote text NOT NULL DEFAULT '',
    verified boolean NOT NULL DEFAULT false,
    error text
);
CREATE TABLE IF NOT EXISTS wiki_links (
    id text PRIMARY KEY,
    wiki_page_id text NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    position integer NOT NULL DEFAULT 0,
    kind text NOT NULL DEFAULT 'wiki',
    target_page_id text NOT NULL DEFAULT '',
    target_slug text NOT NULL DEFAULT '',
    label text NOT NULL DEFAULT '',
    resolved boolean NOT NULL DEFAULT false,
    error text
);
CREATE TABLE IF NOT EXISTS wiki_revisions (
    id text PRIMARY KEY,
    wiki_page_id text NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    event text NOT NULL,
    content_revision integer NOT NULL DEFAULT 0,
    target_revision integer,
    status text NOT NULL DEFAULT 'succeeded',
    before_snapshot jsonb,
    draft_snapshot jsonb,
    after_snapshot jsonb,
    docmost_page_id text NOT NULL DEFAULT '',
    error text NOT NULL DEFAULT '',
    created_by text NOT NULL DEFAULT '',
    created_at double precision NOT NULL DEFAULT 0
);
"""
