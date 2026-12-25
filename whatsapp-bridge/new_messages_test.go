package main

import (
	"database/sql"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	"google.golang.org/protobuf/proto"
)

func newMessages(t *testing.T, db *sql.DB, query string) newMessagesResponse {
	t.Helper()
	rec := httptest.NewRecorder()
	(&Server{db: db, bridge: &Bridge{}}).handleNewMessages(rec, httptest.NewRequest(http.MethodGet, "/api/messages/new?"+query, nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("new?%s: %d %s", query, rec.Code, rec.Body.String())
	}
	var out newMessagesResponse
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func ids(r newMessagesResponse) string {
	var out []string
	for _, m := range r.Messages {
		out = append(out, m.ID)
	}
	return strings.Join(out, " ")
}

func TestNewMessagesFollowTheOrderTheyArrivedIn(t *testing.T) {
	b, db, _ := revokeBridge(t)
	say := func(s string) *waE2E.Message { return &waE2E.Message{Conversation: proto.String(s)} }
	receive(b, revokeClient, revokeClient, false, "A", 1_790_000_100, say("first"))
	receive(b, revokeGroup, revokeOther, false, "B", 1_790_000_200, say("second"))
	receive(b, revokeClient, revokeMe, true, "MINE", 1_790_000_300, say("my own"))

	first := newMessages(t, db, "")
	if ids(first) != "A B" {
		t.Fatalf("new messages are %q, want A and B from both chats, without my own", ids(first))
	}
	if got := ids(newMessages(t, db, "include_own=true")); got != "A B MINE" {
		t.Errorf("with my own: %q", got)
	}

	idle := newMessages(t, db, "after="+first.Cursor)
	if idle.Count != 0 || idle.Cursor != first.Cursor {
		t.Errorf("nothing arrived, and the answer is %+v; want the same cursor %s", idle, first.Cursor)
	}

	// Written before A, delivered now.
	receive(b, revokeClient, revokeClient, false, "LATE", 1_790_000_000, say("sent while offline"))
	if got := ids(newMessages(t, db, "after="+first.Cursor)); got != "LATE" {
		t.Errorf("a message that arrives late: %q, want LATE", got)
	}
}

func TestNewMessagesPageAndLeaveOutHistoryAndDeletions(t *testing.T) {
	b, db, _ := revokeBridge(t)
	for _, id := range []string{"A", "B", "C"} {
		receive(b, revokeClient, revokeClient, false, id, 1_790_000_100, &waE2E.Message{Conversation: proto.String(id)})
	}
	if _, err := db.Exec(`INSERT INTO messages (id, chat_jid, timestamp, type, content_text) VALUES ('OLD', ?, 1790000050, 'text', 'from history')`, revokeClient.String()); err != nil {
		t.Fatal(err)
	}
	page := newMessages(t, db, "limit=2")
	if ids(page) != "A B" || !page.HasMore {
		t.Fatalf("the first page is %q (more: %v)", ids(page), page.HasMore)
	}
	rest := newMessages(t, db, "limit=2&after="+page.Cursor)
	if ids(rest) != "C" || rest.HasMore {
		t.Fatalf("the second page is %q (more: %v)", ids(rest), rest.HasMore)
	}
	if !b.applyRevoke(revokeClient.String(), false, false, revokeClient.String(), "B", 1_790_000_200) {
		t.Fatal("precondition: B is deleted")
	}
	if got := ids(newMessages(t, db, "")); got != "A C" {
		t.Errorf("after B was deleted: %q, want A C", got)
	}
}

func TestNewMessagesRefusesAForeignCursor(t *testing.T) {
	_, db, _ := revokeBridge(t)
	rec := httptest.NewRecorder()
	(&Server{db: db}).handleNewMessages(rec, httptest.NewRequest(http.MethodGet, "/api/messages/new?after=3EB0ABC", nil))
	if rec.Code != http.StatusBadRequest {
		t.Errorf("a message id as the cursor: %d", rec.Code)
	}
}

func TestNewMessagesCleanTheChatsName(t *testing.T) {
	b, db, _ := revokeBridge(t)
	receive(b, revokeGroup, revokeOther, false, "A", 1_790_000_100, &waE2E.Message{Conversation: proto.String("hola")})
	if _, err := db.Exec(`INSERT INTO chats (jid, name, chat_type, created_at, updated_at) VALUES (?, ?, 'group', 0, 0)
		ON CONFLICT(jid) DO UPDATE SET name = excluded.name, chat_type = 'group'`, revokeGroup.String(), "Equipo\n\u202ede   prueba"); err != nil {
		t.Fatal(err)
	}
	got := newMessages(t, db, "")
	if len(got.Messages) != 1 || got.Messages[0].ChatName != "Equipo de prueba" {
		t.Errorf("the chat's name isn't cleaned: %+v", got.Messages)
	}
}

// A message that could not be decrypted is news, and again once it is read.
func TestNewMessagesShowOneThatCouldNotBeDecrypted(t *testing.T) {
	b, db, _ := revokeBridge(t)
	b.handleEvent(&events.UndecryptableMessage{IsUnavailable: true, Info: types.MessageInfo{
		MessageSource: types.MessageSource{Chat: revokeClient, Sender: revokeClient},
		ID:            "A",
		Timestamp:     time.Unix(1_790_000_100, 0),
	}})
	first := newMessages(t, db, "")
	if ids(first) != "A" || !strings.HasPrefix(first.Messages[0].ContentText, undecryptablePrefix) {
		t.Fatalf("the unreadable message: %+v", first.Messages)
	}
	receive(b, revokeClient, revokeClient, false, "A", 1_790_000_100, &waE2E.Message{Conversation: proto.String("hola")})
	again := newMessages(t, db, "after="+first.Cursor)
	if ids(again) != "A" || again.Messages[0].ContentText != "hola" {
		t.Errorf("once it could be read: %+v", again.Messages)
	}
}

func TestMarkReadRefusesAnEmptyList(t *testing.T) {
	rec := httptest.NewRecorder()
	body := strings.NewReader(`{"chat_jid": "573001112233@s.whatsapp.net", "message_ids": []}`)
	(&Server{}).handleMarkRead(rec, httptest.NewRequest(http.MethodPost, "/api/presence/mark_read", body))
	if rec.Code != http.StatusBadRequest {
		t.Errorf("an empty list: %d %s", rec.Code, rec.Body.String())
	}
}
