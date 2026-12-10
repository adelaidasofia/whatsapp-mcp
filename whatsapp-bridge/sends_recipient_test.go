package main

import (
	"database/sql"
	"testing"
)

const (
	recipientGroup  = "120363000000000001@g.us"
	recipientPerson = "15555550100@s.whatsapp.net"
)

func insertRecipientChat(t *testing.T, db *sql.DB, jid, chatType string, name any) {
	t.Helper()
	if _, err := db.Exec(
		`INSERT INTO chats (jid, chat_type, name, created_at, updated_at) VALUES (?, ?, ?, 100, 100)`,
		jid, chatType, name,
	); err != nil {
		t.Fatalf("insert chat %s: %v", jid, err)
	}
}

// TestResolveRecipientNamesAGroup pins what a draft preview shows for a group.
// The preview is the only thing the user reads before approving a send, and a
// group used to appear as its raw JID because only contacts were consulted.
func TestResolveRecipientNamesAGroup(t *testing.T) {
	db := newSendsTestDB(t)
	s := &Server{db: db}
	insertRecipientChat(t, db, recipientGroup, "group", "  Equipo de prueba ")

	display, hit := s.resolveRecipient(t.Context(), recipientGroup)
	if display != "Equipo de prueba (group)" || !hit {
		t.Fatalf("group draft shows %q (hit=%v), want the subject marked as a group", display, hit)
	}
}

// A group the bridge has no subject for must not be given a made-up label: the
// JID and hit=false tell the reader the name is unknown.
func TestResolveRecipientKeepsTheJIDForAGroupWithNoSubject(t *testing.T) {
	db := newSendsTestDB(t)
	s := &Server{db: db}

	if display, hit := s.resolveRecipient(t.Context(), recipientGroup); display != recipientGroup || hit {
		t.Fatalf("unknown group shows %q (hit=%v), want its JID and no hit", display, hit)
	}

	for _, name := range []any{nil, "", "   "} {
		if _, err := db.Exec(`DELETE FROM chats`); err != nil {
			t.Fatalf("clear chats: %v", err)
		}
		insertRecipientChat(t, db, recipientGroup, "group", name)
		if display, hit := s.resolveRecipient(t.Context(), recipientGroup); display != recipientGroup || hit {
			t.Fatalf("group named %#v shows %q (hit=%v), want its JID and no hit", name, display, hit)
		}
	}
}

// A person is still resolved from contacts, and never picks up "(group)" or a
// chat row's name: a direct chat's name is not a reliable label for a person.
func TestResolveRecipientStillReadsContactsForAPerson(t *testing.T) {
	db := newSendsTestDB(t)
	s := &Server{db: db}
	insertRecipientChat(t, db, recipientPerson, "direct", "Nombre del chat")

	if display, hit := s.resolveRecipient(t.Context(), recipientPerson); display != recipientPerson || hit {
		t.Fatalf("person with no contact row shows %q (hit=%v), want the JID and no hit", display, hit)
	}

	if _, err := db.Exec(
		`INSERT INTO contacts (jid, full_name, push_name, created_at, updated_at) VALUES (?, 'Persona de prueba', 'pp', 100, 100)`,
		recipientPerson,
	); err != nil {
		t.Fatalf("insert contact: %v", err)
	}
	if display, hit := s.resolveRecipient(t.Context(), recipientPerson); display != "Persona de prueba" || !hit {
		t.Fatalf("person shows %q (hit=%v), want the address-book name", display, hit)
	}
}
