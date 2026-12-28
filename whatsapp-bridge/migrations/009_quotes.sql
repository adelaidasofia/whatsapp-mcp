-- 009: what a received reply answers.
--
-- quoted_message_id exists since 001 and was never filled for a received
-- message. The sender and the text are kept beside it because the quoted
-- message is often older than the synced history, so its own row is missing.
-- Rows stored before this stay without a quote: WhatsApp sent it only once.

BEGIN;

ALTER TABLE messages ADD COLUMN quoted_sender_jid TEXT;
ALTER TABLE messages ADD COLUMN quoted_text TEXT;

INSERT OR IGNORE INTO schema_version (version, applied_at, description)
VALUES (9, strftime('%s', 'now'), 'messages: the sender and text a reply quotes');

COMMIT;
