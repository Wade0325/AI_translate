-- Migration: transcription_logs 新增 unseen（#428）
-- unseen：轉好了還沒看過、失敗了還沒處理的是 true。原本的資料列是 NULL，當成看過，升級後第一次打開不會跳出一大串
-- Date: 2026-12-26

ALTER TABLE transcription_logs ADD COLUMN IF NOT EXISTS unseen BOOLEAN;
CREATE INDEX IF NOT EXISTS ix_transcription_logs_unseen ON transcription_logs (unseen);
