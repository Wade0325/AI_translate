-- Migration: transcription_logs 新增 started_at 與 upload_filename（#426）
-- started_at：第一次開始轉錄的時間；request_timestamp 從此是送出的時間
-- upload_filename：上傳檔的檔名，應用程式沒有正常關閉時照它找回錄音
-- Date: 2026-12-25

ALTER TABLE transcription_logs ADD COLUMN IF NOT EXISTS started_at TIMESTAMP;
ALTER TABLE transcription_logs ADD COLUMN IF NOT EXISTS upload_filename VARCHAR;
