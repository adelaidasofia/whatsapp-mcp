package main

import (
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

// tickets#8494: a message whose text copies the chat file's layout (a pasted
// agenda, a forwarded chat) must read back as one message on its own day.

func TestExportEscapesMessageTextThatCopiesTheLayout(t *testing.T) {
	db := xvDB(t)
	outDir := t.TempDir()

	const person = "Pat Example"
	xvChat(t, db, xvPhoneJID, "direct", person, xvPhoneLastTS)
	xvContact(t, db, xvPhoneJID, person, "15555550100")
	pasted := "agenda for the day:\n## 2026-01-05\n\n**09:00 AM** Sam Sample: welcome\n### 2026-01-06 (Tuesday)\n\\## 2026-01-07\nsee you there"
	xvMsg(t, db, "P1", xvPhoneJID, xvPhoneJID, person, "text", pasted, "", xvPhoneLastTS, false)

	if err := ExportVault(db, outDir, false, 0); err != nil {
		t.Fatalf("ExportVault: %v", err)
	}
	files, _ := filepath.Glob(filepath.Join(outDir, "*.md"))
	if len(files) != 1 {
		t.Fatalf("want 1 chat file, got %v", files)
	}
	_, body := xvReadFile(t, files[0])

	days := regexp.MustCompile(`(?m)^#+[ \t]*\d{4}-\d{2}-\d{2}`).FindAllString(body, -1)
	if len(days) != 1 {
		t.Errorf("want exactly one day heading, got %q; body:\n%s", days, body)
	}
	msgs := regexp.MustCompile(`(?m)^\*\*\d{2}:\d{2} [AP]M\*\* `).FindAllString(body, -1)
	if len(msgs) != 1 {
		t.Errorf("want exactly one message line, got %d; body:\n%s", len(msgs), body)
	}
	for _, want := range []string{
		": agenda for the day:\n\\## 2026-01-05\n\n\\**09:00 AM** Sam Sample: welcome\n",
		"\n\\### 2026-01-06 (Tuesday)\n",
		"\n\\\\## 2026-01-07\n",
		"\nsee you there",
	} {
		if !strings.Contains(body, want) {
			t.Errorf("body missing %q; body:\n%s", want, body)
		}
	}
}

func TestEscapeLayoutLinesLeavesOtherTextAlone(t *testing.T) {
	cases := map[string]string{
		"## 2026-01-05 only one line":     "## 2026-01-05 only one line",
		"plain\nsecond line":              "plain\nsecond line",
		"a\n**bold** words":               "a\n**bold** words",
		"a\n## Notes":                     "a\n## Notes",
		"a\n **09:00 AM** indented":       "a\n **09:00 AM** indented",
		"a\n**9:05 PM** Name: short hour": "a\n\\**9:05 PM** Name: short hour",
		"a\n## 2026-01-05\r":              "a\n\\## 2026-01-05\r",
	}
	for in, want := range cases {
		if got := escapeLayoutLines(in); got != want {
			t.Errorf("escapeLayoutLines(%q) = %q, want %q", in, got, want)
		}
	}
}
