// new_messages.go — what arrived since the caller last looked, in every chat.
//
// GET /api/messages/new?after=<cursor>&limit=50&include_own=false
//
// An assistant that waits for messages had to list the chats and then each
// chat. The cursor is messages.received_at (migrations/010): a message that
// was written earlier but arrived later is still after it.

package main

import (
	"net/http"
	"strconv"
	"time"
)

const newMessagesMax = 200

// nextReceivedAt is the SQL for a new row's received_at, given the clock in
// milliseconds: always past the last one, also when the clock steps back
// (migrations/010). The WHERE lets SQLite use the partial index; without it
// every message that arrives reads the whole table.
const nextReceivedAt = `MAX(?, 1 + COALESCE((SELECT MAX(received_at) FROM messages WHERE received_at IS NOT NULL), 0))`

type newMessageRow struct {
	messageRow
	ChatName string `json:"chat_name,omitempty"`
	ChatType string `json:"chat_type"`
}

type newMessagesResponse struct {
	Messages []newMessageRow `json:"messages"` // oldest first
	Count    int             `json:"count"`
	// Cursor is the `after` of the next call. It stays as it was while nothing
	// arrives, so a caller that polls gets the same answer until something does.
	Cursor  string `json:"cursor"`
	HasMore bool   `json:"has_more,omitempty"`
}

func (s *Server) handleNewMessages(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	limit := min(max(parseIntDefault(q.Get("limit"), 50), 1), newMessagesMax)
	var after int64
	if raw := q.Get("after"); raw != "" {
		n, err := strconv.ParseInt(raw, 10, 64)
		if err != nil || n < 0 {
			writeJSON(w, http.StatusBadRequest, errorResponse{Error: "after must be the cursor of an earlier answer"})
			return
		}
		after = n
	} else {
		minutes := min(max(parseIntDefault(q.Get("minutes"), 60), 0), 7*24*60)
		after = time.Now().Add(-time.Duration(minutes) * time.Minute).UnixMilli()
	}

	// One row past the limit says whether there is more.
	rows, err := s.db.QueryContext(r.Context(), `
		SELECT m.id, m.chat_jid, COALESCE(m.sender_jid, ''), COALESCE(m.sender_display, ''), m.timestamp, m.type,
		       COALESCE(m.scrubbed_text, COALESCE(m.content_text, '')), m.is_from_me, m.voice_note_transcript,
		       COALESCE(m.quoted_message_id, ''), COALESCE(m.quoted_sender_jid, ''), COALESCE(m.quoted_text, ''),
		       COALESCE(c.name, ''), COALESCE(c.chat_type, 'direct'), m.received_at
		  FROM messages m LEFT JOIN chats c ON c.jid = m.chat_jid
		 WHERE m.received_at > ? AND m.is_deleted = 0 AND (? OR m.is_from_me = 0)
		   AND COALESCE(c.chat_type, 'direct') <> 'broadcast'
		 ORDER BY m.received_at LIMIT ?`, after, q.Get("include_own") == "true", limit+1)
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "query failed", Details: err.Error()})
		return
	}
	defer rows.Close()

	out := newMessagesResponse{Messages: []newMessageRow{}}
	cursor := after
	for rows.Next() {
		if len(out.Messages) == limit {
			out.HasMore = true
			break
		}
		var m newMessageRow
		var fromMe int
		var receivedAt int64
		if err := rows.Scan(&m.ID, &m.ChatJID, &m.SenderJID, &m.SenderDisplay, &m.Timestamp, &m.Type,
			&m.ContentText, &fromMe, &m.Transcript, &m.QuotedID, &m.QuotedSender, &m.QuotedText,
			&m.ChatName, &m.ChatType, &receivedAt); err != nil {
			writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "query failed", Details: err.Error()})
			return
		}
		m.IsFromMe = fromMe == 1
		// Whoever made the group chose its name: cleaned as in a draft's preview.
		m.ChatName = groupSubjectLabel(m.ChatName)
		m.QuotedText, _ = Scrub(m.QuotedText)
		m.QuotedID, m.QuotedSender = plainQuoteRef(m.QuotedID, m.QuotedSender)
		if m.Transcript != nil {
			scrubbed, _ := Scrub(*m.Transcript)
			m.Transcript = &scrubbed
		}
		cursor = receivedAt
		out.Messages = append(out.Messages, m)
	}
	if err := rows.Err(); err != nil {
		writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "query failed", Details: err.Error()})
		return
	}
	out.Count = len(out.Messages)
	out.Cursor = strconv.FormatInt(cursor, 10)
	writeJSON(w, http.StatusOK, out)
}
