package main

import (
	"strings"
	"testing"

	"go.mau.fi/whatsmeow/proto/waE2E"
	"google.golang.org/protobuf/proto"
)

func replyTo(id, sender string, quoted *waE2E.Message) *waE2E.ContextInfo {
	return &waE2E.ContextInfo{StanzaID: proto.String(id), Participant: proto.String(sender), QuotedMessage: quoted}
}

func TestQuoteFromReadsEveryKindOfReply(t *testing.T) {
	ci := replyTo("Q1", revokeOther.String(), &waE2E.Message{Conversation: proto.String("Friday or Saturday?")})
	want := quote{MessageID: "Q1", SenderJID: revokeOther.String(), Text: "Friday or Saturday?"}
	for name, m := range map[string]*waE2E.Message{
		"text":  {ExtendedTextMessage: &waE2E.ExtendedTextMessage{Text: proto.String("Friday"), ContextInfo: ci}},
		"photo": {ImageMessage: &waE2E.ImageMessage{ContextInfo: ci}},
		"voice": {AudioMessage: &waE2E.AudioMessage{PTT: proto.Bool(true), ContextInfo: ci}},
		"disappearing": {EphemeralMessage: &waE2E.FutureProofMessage{Message: &waE2E.Message{
			ExtendedTextMessage: &waE2E.ExtendedTextMessage{Text: proto.String("Friday"), ContextInfo: ci}}}},
	} {
		if got := quoteFrom(m); got != want {
			t.Errorf("%s: %+v, want %+v", name, got, want)
		}
	}
}

func TestQuoteFromMediaAndNonReplies(t *testing.T) {
	photo := &waE2E.Message{ImageMessage: &waE2E.ImageMessage{}}
	m := &waE2E.Message{ExtendedTextMessage: &waE2E.ExtendedTextMessage{Text: proto.String("nice"), ContextInfo: replyTo("Q1", "a@lid", photo)}}
	if got := quoteFrom(m).Text; got != "[image]" {
		t.Errorf("a quoted photo reads %q, want [image]", got)
	}
	for name, m := range map[string]*waE2E.Message{
		"plain":     {Conversation: proto.String("hi")},
		"forwarded": {ExtendedTextMessage: &waE2E.ExtendedTextMessage{Text: proto.String("hi"), ContextInfo: &waE2E.ContextInfo{IsForwarded: proto.Bool(true)}}},
		"nothing":   nil,
	} {
		if got := quoteFrom(m); got != (quote{}) {
			t.Errorf("%s: quotes %+v, want nothing", name, got)
		}
	}
}

func reply(text, id string, quoted string) *waE2E.Message {
	return &waE2E.Message{ExtendedTextMessage: &waE2E.ExtendedTextMessage{
		Text: proto.String(text), ContextInfo: replyTo(id, revokeClient.String(), &waE2E.Message{Conversation: proto.String(quoted)}),
	}}
}

func TestAReceivedReplyListsWhatItAnswers(t *testing.T) {
	b, db, _ := revokeBridge(t)
	receive(b, revokeGroup, revokeOther, false, "A1", 1_790_000_000, reply("that one", "OLD", "the blue one"))
	got := listMessages(t, db, revokeGroup.String())
	for _, want := range []string{`"quoted_message_id":"OLD"`, `"quoted_text":"the blue one"`, `"quoted_sender_jid":"` + revokeClient.String() + `"`} {
		if !strings.Contains(got, want) {
			t.Errorf("the list lacks %s: %s", want, got)
		}
	}
}

func TestADeletedMessageIsGoneFromTheRepliesThatQuoteIt(t *testing.T) {
	const secret = "my account is 123-456"
	revoke := func(b *Bridge, ts int64) {
		receive(b, revokeGroup, revokeClient, false, "R", ts, revokeFrom(revokeClient, revokeGroup, revokeClient, "M1"))
	}
	for name, run := range map[string]func(b *Bridge){
		"deleted after the reply": func(b *Bridge) {
			receive(b, revokeGroup, revokeClient, false, "M1", 1_790_000_000, &waE2E.Message{Conversation: proto.String(secret)})
			receive(b, revokeGroup, revokeOther, false, "A1", 1_790_000_010, reply("ok", "M1", secret))
			revoke(b, 1_790_000_020)
		},
		"deleted before the reply": func(b *Bridge) {
			receive(b, revokeGroup, revokeClient, false, "M1", 1_790_000_000, &waE2E.Message{Conversation: proto.String(secret)})
			revoke(b, 1_790_000_010)
			receive(b, revokeGroup, revokeOther, false, "A1", 1_790_000_020, reply("ok", "M1", secret))
		},
		"never stored itself": func(b *Bridge) {
			receive(b, revokeGroup, revokeOther, false, "A1", 1_790_000_010, reply("ok", "M1", secret))
			revoke(b, 1_790_000_020)
		},
	} {
		t.Run(name, func(t *testing.T) {
			b, db, _ := revokeBridge(t)
			run(b)
			got := listMessages(t, db, revokeGroup.String())
			if strings.Contains(got, secret) {
				t.Errorf("a reply still shows the deleted message: %s", got)
			}
			if !strings.Contains(got, `"quoted_message_id":"M1"`) {
				t.Errorf("the reply lost what it answers: %s", got)
			}
		})
	}
}
