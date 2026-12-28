// quotes.go — what a received reply answers.
//
// A reply names the message it answers in its ContextInfo, and carries a copy
// of it. The bridge read neither, so messages.quoted_message_id stayed empty
// for every received message and a reply of "yes, that one" could not be
// understood from the store.
//
// The copy is kept beside the id because the message itself is often not in
// the store: it can be older than the synced history. It is a second place a
// person's words live, so a delete-for-everyone clears it too (revoke.go).

package main

import (
	"context"
	"database/sql"
	"log"
	"regexp"

	"go.mau.fi/whatsmeow/proto/waE2E"
	"google.golang.org/protobuf/reflect/protoreflect"
)

// quote is the message a received message answers. The zero value means none.
type quote struct {
	MessageID string
	SenderJID string
	Text      string
}

// The sender's own app writes the quoted id and sender inside the encrypted
// message, so WhatsApp's servers can't check them and either can hold any
// sentence. They are kept only in the shape a real one has.
var (
	quotedIDShape     = regexp.MustCompile(`^[A-Za-z0-9._:-]{1,128}$`)
	quotedSenderShape = regexp.MustCompile(`^[0-9]{1,32}(\.[0-9]{1,5})?(:[0-9]{1,5})?@(s\.whatsapp\.net|c\.us|lid|hosted|hosted\.lid|bot|g\.us|broadcast|newsletter)$`)
)

// plainQuoteRef drops a quoted id or sender that is not in that shape. It runs
// when a message is stored and again when it is listed, for rows stored before
// the check existed.
func plainQuoteRef(id, sender string) (string, string) {
	if !quotedIDShape.MatchString(id) {
		id = ""
	}
	if !quotedSenderShape.MatchString(sender) {
		sender = ""
	}
	return id, sender
}

// quoteFrom reads what a message answers. Any message type can be a reply (a
// photo, a voice note, a poll), and each carries its own contextInfo, so the
// field is found by name rather than by listing the types.
func quoteFrom(raw *waE2E.Message) quote {
	m := unwrapEnvelope(raw)
	if m == nil {
		return quote{}
	}
	var info *waE2E.ContextInfo
	m.ProtoReflect().Range(func(fd protoreflect.FieldDescriptor, v protoreflect.Value) bool {
		if fd.Kind() != protoreflect.MessageKind || fd.IsList() || fd.IsMap() {
			return true
		}
		inner := v.Message()
		cf := inner.Descriptor().Fields().ByName("contextInfo")
		if cf == nil || cf.Kind() != protoreflect.MessageKind || cf.IsList() || !inner.Has(cf) {
			return true
		}
		// A forwarded or mentioning message has a contextInfo without a
		// stanza id: it answers nothing.
		if ci, ok := inner.Get(cf).Message().Interface().(*waE2E.ContextInfo); ok && ci.GetStanzaID() != "" {
			info = ci
			return false
		}
		return true
	})
	if info == nil {
		return quote{}
	}
	id, sender := plainQuoteRef(info.GetStanzaID(), info.GetParticipant())
	if id == "" {
		// Without its id the copied text could never be cleared when the
		// message it copies is deleted for everyone.
		return quote{}
	}
	return quote{MessageID: id, SenderJID: sender, Text: quotedText(info.GetQuotedMessage())}
}

// quotedText is the quoted copy as text: what it says, or its type in brackets
// when it is media without a caption.
func quotedText(m *waE2E.Message) string {
	if m == nil {
		return ""
	}
	text, msgType := extractContentFromProto(m)
	if text != "" || msgType == "system" {
		return text
	}
	return "[" + msgType + "]"
}

// withoutDeleted drops the copied text when the message it copies was deleted
// for everyone before the reply was stored.
func (q quote) withoutDeleted(db *sql.DB) quote {
	if q.Text == "" {
		return q
	}
	var deleted int
	err := db.QueryRow(`SELECT is_deleted FROM messages WHERE id = ?`, q.MessageID).Scan(&deleted)
	if err == nil && deleted == 1 {
		q.Text = ""
	}
	return q
}

// storedTextIn is the text of a stored message, when it is in one of these
// chats: a reply must not bring in the text of a message from another chat.
func storedTextIn(ctx context.Context, db *sql.DB, messageID string, chats []string) string {
	var text string
	_ = db.QueryRowContext(ctx,
		`SELECT COALESCE(content_text, '') FROM messages
		  WHERE id = ? AND is_deleted = 0 AND chat_jid IN (`+inClausePlaceholders(len(chats))+`)`,
		append([]any{messageID}, jidsToArgs(chats)...)...,
	).Scan(&text)
	return text
}

// forgetQuotedText clears the copies replies hold of a deleted message. chats
// narrows it to those chats: a revoke of a message the bridge never stored
// could not be checked against its author, so it reaches only its own chat.
func forgetQuotedText(db *sql.DB, messageID string, chats ...string) {
	query := `UPDATE messages SET quoted_text = NULL WHERE quoted_message_id = ?`
	args := []any{messageID}
	if len(chats) > 0 {
		query += ` AND chat_jid IN (` + inClausePlaceholders(len(chats)) + `)`
		args = append(args, jidsToArgs(chats)...)
	}
	if _, err := db.Exec(query, args...); err != nil {
		log.Printf("revoke: clearing the quoted copies of a deleted message failed: %v", err)
	}
}
