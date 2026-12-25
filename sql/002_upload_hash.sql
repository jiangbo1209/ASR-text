-- 兼容已有数据卷。启动时应用会为仍可读取的历史文件补算摘要。
ALTER TABLE recordings ADD COLUMN IF NOT EXISTS content_sha256 bytea
    CHECK (octet_length(content_sha256) = 32);

-- 旧库可能包含多份相同音频，保留这些录音及任务。新建时按内容获取事务锁。
CREATE INDEX IF NOT EXISTS ix_recordings_content
    ON recordings (content_sha256, created_at DESC, id DESC);
