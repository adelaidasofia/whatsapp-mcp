package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// tickets#8494: the vault export took a push name of "…" as a person's name,
// for the file name and for every line they wrote. The file name is how a
// person is found in the vault and in the brain map, so a name with no letter
// or digit counts as no name and the next known name is used.
// Fixture identities are synthetic (555 numbers, made-up LIDs).

func TestExportPlaceholderPushNameGivesWayToAddressBook(t *testing.T) {
	db := xvDB(t)
	xvChat(t, db, xvLIDJID, "direct", "", xvLIDLastTS)
	xvContact(t, db, xvLIDJID, "…", "")
	xvAlias(t, db, xvLIDJID, xvPhoneJID)
	if _, err := writeContactName(t.Context(), db, xvPhoneJID, xvPersonName, 1); err != nil {
		t.Fatalf("writeContactName: %v", err)
	}
	xvMsg(t, db, "L1", xvLIDJID, xvLIDJID, "…", "text", "hola", "", xvLIDLastTS, false)

	outDir := t.TempDir()
	if err := ExportVault(db, outDir, false, 0); err != nil {
		t.Fatalf("ExportVault: %v", err)
	}
	if _, err := os.Stat(filepath.Join(outDir, "….md")); err == nil {
		t.Fatalf(`the chat was filed as "….md"`)
	}
	_, body := xvReadFile(t, filepath.Join(outDir, xvPersonName+".md"))
	if !strings.Contains(body, xvPersonName+": hola") {
		t.Errorf("their message is not labelled %q:\n%s", xvPersonName, body)
	}
	if strings.Contains(body, "…:") {
		t.Errorf(`a message is labelled "…":`+"\n%s", body)
	}
}

func TestExportPlaceholderPushNameAloneIsNoName(t *testing.T) {
	db := xvDB(t)
	xvChat(t, db, xvPhoneJID, "direct", "", xvPhoneLastTS)
	xvContact(t, db, xvPhoneJID, "…", "15555550100")
	xvMsg(t, db, "P1", xvPhoneJID, xvPhoneJID, "…", "text", "hola", "", xvPhoneLastTS, false)

	outDir := t.TempDir()
	if err := ExportVault(db, outDir, false, 0); err != nil {
		t.Fatalf("ExportVault: %v", err)
	}
	entries, err := os.ReadDir(outDir)
	if err != nil {
		t.Fatal(err)
	}
	var files []string
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), ".md") {
			files = append(files, e.Name())
		}
	}
	if len(files) != 1 {
		t.Fatalf("files = %v, want one chat file", files)
	}
	if strings.ContainsRune(files[0], '…') {
		t.Errorf("file %q is named after the placeholder", files[0])
	}
	_, body := xvReadFile(t, filepath.Join(outDir, files[0]))
	if strings.Contains(body, "…:") {
		t.Errorf(`a message is labelled "…":`+"\n%s", body)
	}
}
