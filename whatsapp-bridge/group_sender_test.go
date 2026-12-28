package main

import (
	"context"
	"reflect"
	"testing"

	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
	"google.golang.org/protobuf/proto"
)

func TestAGroupsReceiptsNameEachAuthor(t *testing.T) {
	b, db, _ := revokeBridge(t)
	text := &waE2E.Message{Conversation: proto.String("hi")}
	device := revokeClient
	device.Device = 7
	receive(b, revokeGroup, device, false, "A1", 1_790_000_000, text)
	receive(b, revokeGroup, revokeOther, false, "B1", 1_790_000_010, text)
	receive(b, revokeGroup, revokeClient, false, "A2", 1_790_000_020, text)
	receive(b, revokeGroup, revokeMe, true, "ME", 1_790_000_030, text)

	got, unknown, err := readReceipts(context.Background(), db, revokeGroup, []string{"A1", "B1", "A2", "ME", "GONE"})
	if err != nil {
		t.Fatal(err)
	}
	want := []receipt{
		{Sender: revokeClient, IDs: []types.MessageID{"A1", "A2"}},
		{Sender: revokeOther, IDs: []types.MessageID{"B1"}},
	}
	if !reflect.DeepEqual(got, want) || !reflect.DeepEqual(unknown, []string{"GONE"}) {
		t.Errorf("receipts %+v, unknown %v; want %+v and GONE", got, unknown, want)
	}

	recent, err := recentIncoming(context.Background(), db, []string{revokeGroup.String()}, 1_790_000_010)
	if err != nil || !reflect.DeepEqual(recent, []string{"A2", "B1"}) {
		t.Errorf("the chat's recent messages are %v (%v), want A2 and B1", recent, err)
	}
}

func TestADirectChatsReceiptNamesNobody(t *testing.T) {
	_, db, _ := revokeBridge(t)
	got, unknown, err := readReceipts(context.Background(), db, revokeClient, []string{"X", "Y"})
	if err != nil || len(unknown) != 0 || len(got) != 1 || !got[0].Sender.IsEmpty() || len(got[0].IDs) != 2 {
		t.Errorf("receipts %+v, unknown %v, %v", got, unknown, err)
	}
}

func TestAGroupReactionNamesTheMessagesAuthor(t *testing.T) {
	b, db, _ := revokeBridge(t)
	text := &waE2E.Message{Conversation: proto.String("hi")}
	receive(b, revokeGroup, revokeOther, false, "B1", 1_790_000_010, text)
	receive(b, revokeGroup, revokeMe, true, "ME", 1_790_000_030, text)
	receive(b, revokeClient, revokeClient, false, "D1", 1_790_000_030, text)
	ctx := context.Background()

	if k, err := reactionKey(ctx, db, revokeGroup, "B1"); err != nil || k.GetParticipant() != revokeOther.String() || k.GetFromMe() {
		t.Errorf("someone's message: %v, %v", k, err)
	}
	if k, err := reactionKey(ctx, db, revokeGroup, "ME"); err != nil || k.Participant != nil || !k.GetFromMe() {
		t.Errorf("one's own message: %v, %v", k, err)
	}
	if k, err := reactionKey(ctx, db, revokeClient, "D1"); err != nil || k.Participant != nil || k.GetFromMe() {
		t.Errorf("a direct chat: %v, %v", k, err)
	}
	if _, err := reactionKey(ctx, db, revokeGroup, "GONE"); err == nil {
		t.Error("a reaction to an unknown group message would match nothing and must be refused")
	}
}

func TestRecordingIsComposingAudio(t *testing.T) {
	if p, m, ok := chatPresence("recording"); !ok || p != types.ChatPresenceComposing || m != types.ChatPresenceMediaAudio {
		t.Errorf("recording: %v %v %v", p, m, ok)
	}
	if _, _, ok := chatPresence("singing"); ok {
		t.Error("an unknown state was accepted")
	}
}
