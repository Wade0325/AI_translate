-- Migration: transcription_logs 新增 needs_attention，取代 unseen（#429）
-- needs_attention：轉好了還沒看過、失敗了還沒處理的是 true。原本的資料列是 NULL，當成看過，分頁寫出數字之前累積的不會跳出一大串；unseen 留著不再讀
-- Date: 2027-01-01

ALTER TABLE transcription_logs ADD COLUMN IF NOT EXISTS needs_attention BOOLEAN;
CREATE INDEX IF NOT EXISTS ix_transcription_logs_needs_attention ON transcription_logs (needs_attention);
