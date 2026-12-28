package main

import (
	"encoding/json"
	"net/http"
	"time"

	"go.mau.fi/whatsmeow/types"
)

// Presence endpoints: low-consequence state changes that do not need a
// draft+confirm pattern.
//
//  POST /api/presence/mark_read      body: {"chat_jid": "...", "message_ids": ["id1","id2"]}; without message_ids, the chat's last 24 hours; an empty list is refused
//  POST /api/presence/typing         body: {"chat_jid": "...", "state": "composing"|"recording"|"paused"}
//  POST /api/presence/online         body: {"online": true|false}
//
// These fire a single whatsmeow call each. Still gated by IsConnected() so
// we do not attempt to operate against a dead socket.

type markReadRequest struct {
	ChatJID    string   `json:"chat_jid"`
	MessageIDs []string `json:"message_ids"`
}

func (s *Server) handleMarkRead(w http.ResponseWriter, r *http.Request) {
	var req markReadRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "invalid JSON", Details: err.Error()})
		return
	}
	if req.ChatJID == "" {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "chat_jid required"})
		return
	}
	// Only leaving the list out means "the recent ones". An empty list names
	// nothing, and must not tell a day's worth of people they were read.
	if req.MessageIDs != nil && len(req.MessageIDs) == 0 {
		writeJSON(w, http.StatusBadRequest, errorResponse{
			Error:   "message_ids is empty",
			Details: "name the messages, or leave message_ids out to mark what others wrote in the last 24 hours",
		})
		return
	}
	if !s.bridge.IsConnected() {
		writeJSON(w, http.StatusServiceUnavailable, errorResponse{Error: "bridge not connected"})
		return
	}
	chatJID, err := types.ParseJID(req.ChatJID)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "invalid chat_jid", Details: err.Error()})
		return
	}

	ids := req.MessageIDs
	if len(ids) == 0 {
		family, err := resolveAliases(r.Context(), s.db, req.ChatJID)
		if err != nil {
			family = []string{req.ChatJID}
		}
		if ids, err = recentIncoming(r.Context(), s.db, family, time.Now().Add(-markReadWindowHours*time.Hour).Unix()); err != nil {
			writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "query failed", Details: err.Error()})
			return
		}
	}
	receipts, unknown, err := readReceipts(r.Context(), s.db, chatJID, ids)
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, errorResponse{Error: "query failed", Details: err.Error()})
		return
	}
	marked := 0
	for _, rc := range receipts {
		if len(rc.IDs) == 0 {
			continue
		}
		if err := s.bridge.client.MarkRead(r.Context(), rc.IDs, time.Now(), chatJID, rc.Sender); err != nil {
			writeJSON(w, http.StatusBadGateway, errorResponse{Error: "mark read failed", Details: err.Error()})
			return
		}
		marked += len(rc.IDs)
	}
	if marked == 0 && len(unknown) > 0 {
		writeJSON(w, http.StatusNotFound, errorResponse{
			Error:   "messages not in the store",
			Details: "a group's read receipt names each message's author, and none of these messages is stored",
		})
		return
	}

	_, _ = s.db.ExecContext(r.Context(), `UPDATE chats SET unread_count = 0 WHERE jid = ?`, req.ChatJID)

	out := map[string]any{"status": "ok", "chat_jid": req.ChatJID, "marked": marked}
	if len(unknown) > 0 {
		out["unknown_message_ids"] = unknown
	}
	writeJSON(w, http.StatusOK, out)
}

type typingRequest struct {
	ChatJID string `json:"chat_jid"`
	State   string `json:"state"` // "composing" | "recording" | "paused"
}

func (s *Server) handleTyping(w http.ResponseWriter, r *http.Request) {
	var req typingRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "invalid JSON", Details: err.Error()})
		return
	}
	if req.ChatJID == "" {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "chat_jid required"})
		return
	}
	if req.State == "" {
		req.State = "composing"
	}
	presence, media, ok := chatPresence(req.State)
	if !ok {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "state must be 'composing', 'recording' or 'paused'"})
		return
	}
	if !s.bridge.IsConnected() {
		writeJSON(w, http.StatusServiceUnavailable, errorResponse{Error: "bridge not connected"})
		return
	}

	chatJID, err := types.ParseJID(req.ChatJID)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "invalid chat_jid", Details: err.Error()})
		return
	}

	if err := s.bridge.client.SendChatPresence(r.Context(), chatJID, presence, media); err != nil {
		writeJSON(w, http.StatusBadGateway, errorResponse{Error: "typing signal failed", Details: err.Error()})
		return
	}

	writeJSON(w, http.StatusOK, map[string]any{"status": "ok", "chat_jid": req.ChatJID, "state": req.State})
}

// chatPresence is what WhatsApp calls a state: recording is composing audio.
func chatPresence(state string) (types.ChatPresence, types.ChatPresenceMedia, bool) {
	switch state {
	case "composing":
		return types.ChatPresenceComposing, types.ChatPresenceMediaText, true
	case "recording":
		return types.ChatPresenceComposing, types.ChatPresenceMediaAudio, true
	case "paused":
		return types.ChatPresencePaused, types.ChatPresenceMediaText, true
	}
	return "", "", false
}

type onlineRequest struct {
	Online bool `json:"online"`
}

func (s *Server) handleOnline(w http.ResponseWriter, r *http.Request) {
	var req onlineRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, errorResponse{Error: "invalid JSON", Details: err.Error()})
		return
	}
	if !s.bridge.IsConnected() {
		writeJSON(w, http.StatusServiceUnavailable, errorResponse{Error: "bridge not connected"})
		return
	}

	presence := types.PresenceUnavailable
	if req.Online {
		presence = types.PresenceAvailable
	}
	if err := s.bridge.client.SendPresence(r.Context(), presence); err != nil {
		writeJSON(w, http.StatusBadGateway, errorResponse{Error: "presence failed", Details: err.Error()})
		return
	}

	writeJSON(w, http.StatusOK, map[string]any{"status": "ok", "online": req.Online})
}
