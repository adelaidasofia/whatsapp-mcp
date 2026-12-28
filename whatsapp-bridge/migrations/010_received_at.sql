-- 010: when a message reached the bridge.
--
-- timestamp is when it was written. A message sent while the bridge was offline
-- arrives later with an older timestamp, so "everything after the last one I
-- saw" by timestamp skips it. received_at is this bridge's own clock in
-- milliseconds, strictly increasing, and set only for messages received live:
-- history sync and imports leave it NULL, because old messages are not new.

BEGIN;

ALTER TABLE messages ADD COLUMN received_at INTEGER;
CREATE INDEX IF NOT EXISTS idx_messages_received_at ON messages(received_at) WHERE received_at IS NOT NULL;

INSERT OR IGNORE INTO schema_version (version, applied_at, description)
VALUES (10, strftime('%s', 'now'), 'messages.received_at: the order messages arrived in');

COMMIT;
