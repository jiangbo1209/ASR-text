-- 自动重试可跨重启保留。计数按阶段使用：进入 summarizing 时归零。
ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS auto_retry_count integer NOT NULL DEFAULT 0
        CHECK (auto_retry_count BETWEEN 0 AND 3),
    ADD COLUMN IF NOT EXISTS next_retry_at timestamptz
        CHECK (next_retry_at IS NULL OR status IN ('pending', 'transcribing', 'summarizing'));

-- 兼容历史数据：已失败任务保持 failed，新的失败从自动重试次数 0 开始计数。
CREATE INDEX IF NOT EXISTS ix_tasks_retry_due
    ON tasks (next_retry_at) WHERE next_retry_at IS NOT NULL;
