-- 首次启动由应用在同一个事务中执行。本脚本也可通过 psql -1 -f 手动执行。
CREATE TABLE IF NOT EXISTS recordings (
    id uuid PRIMARY KEY,
    original_name text NOT NULL CHECK (btrim(original_name) <> ''),
    storage_key text NOT NULL UNIQUE,
    size_bytes bigint NOT NULL CHECK (size_bytes BETWEEN 1 AND 52428800),
    created_at timestamptz NOT NULL DEFAULT now(),
    deleting_at timestamptz
);

CREATE TABLE IF NOT EXISTS tasks (
    id uuid PRIMARY KEY,
    recording_id uuid NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    attempt_no integer NOT NULL DEFAULT 1 CHECK (attempt_no >= 1),
    retry_of uuid UNIQUE,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'transcribing', 'summarizing', 'done', 'failed')),
    claim_id uuid,
    transcript text,
    summary_json jsonb,
    failed_stage text,
    error_code text,
    error_message text,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    UNIQUE (recording_id, attempt_no),
    UNIQUE (recording_id, id),
    FOREIGN KEY (recording_id, retry_of) REFERENCES tasks(recording_id, id),
    CHECK ((attempt_no = 1) = (retry_of IS NULL)),
    CHECK (retry_of IS DISTINCT FROM id),
    CHECK (claim_id IS NULL OR status IN ('transcribing', 'summarizing')),
    CHECK ((status IN ('done', 'failed')) = (finished_at IS NOT NULL)),
    CHECK (status NOT IN ('summarizing', 'done') OR NULLIF(btrim(transcript), '') IS NOT NULL),
    CHECK ((status = 'done') = (summary_json IS NOT NULL)),
    CHECK (summary_json IS NULL OR (
        jsonb_typeof(summary_json) = 'object'
        AND summary_json ?& ARRAY['summary', 'key_points', 'todos']
        AND jsonb_typeof(summary_json->'summary') = 'string'
        AND btrim(summary_json->>'summary') <> ''
        AND jsonb_typeof(summary_json->'key_points') = 'array'
        AND jsonb_typeof(summary_json->'todos') = 'array'
    )),
    CHECK (
        (status = 'failed' AND failed_stage IS NOT NULL
            AND failed_stage IN ('pending', 'transcribing', 'summarizing')
            AND error_code IS NOT NULL AND error_message IS NOT NULL)
        OR (status <> 'failed' AND failed_stage IS NULL
            AND error_code IS NULL AND error_message IS NULL)
    )
);

-- 一份录音允许多条历史任务，但只能有一条尚未完成的任务。
CREATE UNIQUE INDEX IF NOT EXISTS uq_tasks_active
    ON tasks (recording_id) WHERE status IN ('pending', 'transcribing', 'summarizing');
CREATE INDEX IF NOT EXISTS ix_tasks_ready
    ON tasks (created_at, id)
    WHERE claim_id IS NULL AND status IN ('pending', 'transcribing', 'summarizing');
CREATE INDEX IF NOT EXISTS ix_recordings_recent
    ON recordings (created_at DESC, id DESC) WHERE deleting_at IS NULL;
