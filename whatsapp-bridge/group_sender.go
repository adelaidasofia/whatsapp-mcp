// group_sender.go — whose message it is.
//
// In a group WhatsApp identifies a message by its id AND its author. A read
// receipt or a reaction that leaves the author out is accepted by the socket
// and matches nothing, so the call looks like a success and the group stays
// unread. A direct chat has only one other side and needs neither.

package main

import (
	"context"
	"database/sql"
	"fmt"

	"go.mau.fi/whatsmeow/proto/waCommon"
	"go.mau.fi/whatsmeow/types"
	"google.golang.org/protobuf/proto"
)

// markReadWindowHours and markReadMax bound which messages count as the chat's
// recent ones when a caller marks a chat read without naming any.
const (
	markReadWindowHours = 24
	markReadMax         = 50
)

// receipt is one read receipt: whatsmeow takes ids of one author at a time.
type receipt struct {
	Sender types.JID
	IDs    []types.MessageID
}

// recentIncoming lists the ids others sent in these chats since a time, newest
// first.
func recentIncoming(ctx context.Context, db *sql.DB, chats []string, since int64) ([]string, error) {
	rows, err := db.QueryContext(ctx, fmt.Sprintf(`
		SELECT id FROM messages
		 WHERE chat_jid IN (%s) AND is_from_me = 0 AND is_deleted = 0 AND timestamp >= ?
		 ORDER BY timestamp DESC, id DESC LIMIT ?`, inClausePlaceholders(len(chats))),
		append(jidsToArgs(chats), since, markReadMax)...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var ids []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			return nil, err
		}
		ids = append(ids, id)
	}
	return ids, rows.Err()
}

// readReceipts sorts ids into one receipt per author. unknown holds the ids of
// a group whose author the store doesn't know: no receipt can name them.
func readReceipts(ctx context.Context, db *sql.DB, chat types.JID, ids []string) (out []receipt, unknown []string, err error) {
	if chat.Server != types.GroupServer {
		r := receipt{}
		for _, id := range ids {
			r.IDs = append(r.IDs, types.MessageID(id))
		}
		return []receipt{r}, nil, nil
	}
	at := map[types.JID]int{}
	for _, id := range ids {
		sender, fromMe, err := messageAuthor(ctx, db, chat, id)
		if err != nil {
			return nil, nil, err
		}
		if fromMe {
			continue // one's own message has nothing to mark
		}
		if sender.IsEmpty() {
			unknown = append(unknown, id)
			continue
		}
		i, ok := at[sender]
		if !ok {
			i = len(out)
			at[sender] = i
			out = append(out, receipt{Sender: sender})
		}
		out[i].IDs = append(out[i].IDs, types.MessageID(id))
	}
	return out, unknown, nil
}

// messageAuthor is who wrote a stored message of a chat, without the device.
// An empty JID means the store doesn't say.
func messageAuthor(ctx context.Context, db *sql.DB, chat types.JID, id string) (types.JID, bool, error) {
	var sender string
	var fromMe int
	err := db.QueryRowContext(ctx,
		`SELECT COALESCE(sender_jid, ''), is_from_me FROM messages WHERE id = ? AND chat_jid = ?`, id, chat.String(),
	).Scan(&sender, &fromMe)
	if err == sql.ErrNoRows {
		return types.EmptyJID, false, nil
	}
	if err != nil {
		return types.EmptyJID, false, err
	}
	jid, err := types.ParseJID(sender)
	if err != nil || jid.User == "" {
		return types.EmptyJID, fromMe == 1, nil
	}
	return jid.ToNonAD(), fromMe == 1, nil
}

// reactionKey names the message a reaction is for.
func reactionKey(ctx context.Context, db *sql.DB, chat types.JID, id string) (*waCommon.MessageKey, error) {
	key := &waCommon.MessageKey{RemoteJID: proto.String(chat.String()), ID: proto.String(id)}
	if chat.Server != types.GroupServer {
		var fromMe int
		_ = db.QueryRowContext(ctx, `SELECT is_from_me FROM messages WHERE id = ?`, id).Scan(&fromMe)
		key.FromMe = proto.Bool(fromMe == 1)
		return key, nil
	}
	sender, fromMe, err := messageAuthor(ctx, db, chat, id)
	if err != nil {
		return nil, err
	}
	key.FromMe = proto.Bool(fromMe)
	if !fromMe {
		if sender.IsEmpty() {
			return nil, fmt.Errorf("message %s is not in the store, so its author in the group is unknown", id)
		}
		key.Participant = proto.String(sender.String())
	}
	return key, nil
}
