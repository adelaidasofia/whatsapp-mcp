// sends_media.go — outbound media for the draft/confirm send flow.
//
// The `sends` table has carried `content_file_path` and `content_media_mime`
// columns, and allowed send_type 'file' and 'audio', since the initial
// migration; only the code was missing. This file fills that gap.
//
// Two invariants shape the design:
//
//  1. The confirm step is the ONLY place an outbound network call happens
//     (see the contract at the top of sends.go). Uploading at draft time
//     would push the user's bytes to WhatsApp's servers before they approved
//     the send, quietly weakening the guarantee the two-step flow exists to
//     provide. So drafts only ever touch the local disk; Upload runs in
//     confirm.
//
//  2. Nothing here mutates a draft's stored bytes; deletion is the caller's
//     job, and sends.go does it at three points: a failed draft insert, a
//     confirm that finds the draft already expired, and a successful send
//     (where Upload has already happened, so the file is spent).
//
//     One gap remains, stated rather than implied: a draft that is created and
//     then simply abandoned keeps its bytes until someone tries to confirm it.
//     There is no periodic sweeper. That path leaks one file per abandoned
//     draft, unlike the send path, which used to leak one per message sent.
//
// Voice notes are the one place a plain file is not enough: WhatsApp renders
// a message as a voice note (PTT) only when the audio is Opus in an Ogg
// container. Anything else has to be transcoded, which needs ffmpeg — already
// a dependency of the transcription path, so ffmpegBin() is reused rather
// than introducing a second way to find it.

package main

import (
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"io"
	"mime"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"google.golang.org/protobuf/proto"
)

// WhatsApp's own ceilings. Documents are the most permissive; images and
// audio are rejected server-side well below that. Checking locally turns a
// confusing remote failure into a clear message before anything is uploaded.
const (
	maxImageBytes    = 16 << 20  // 16 MiB
	maxAudioBytes    = 16 << 20  // 16 MiB
	maxDocumentBytes = 100 << 20 // 100 MiB
)

// opusOggMIMEs are the containers WhatsApp accepts for a voice note as-is.
var opusOggMIMEs = map[string]bool{
	"audio/ogg":              true,
	"audio/ogg; codecs=opus": true,
	"audio/opus":             true,
}

// outboundDir is where draft bytes wait between create and confirm. Kept
// separate from the inbound media folder so a cleanup sweep over abandoned
// drafts can never touch downloaded history.
func outboundDir(cfg *Config) string {
	return filepath.Join(cfg.MediaPath, "outbound")
}

// outboundFile is what a materialized draft body amounts to: bytes on local
// disk, a content type, and the name the recipient should see.
//
// Filename is carried out of here rather than read back off the request
// because a URL download is the one input mode that can discover a name the
// caller never supplied — from Content-Disposition. Without it a document
// fetched from Drive would reach the recipient named after the draft id.
type outboundFile struct {
	Path     string
	MIME     string
	Filename string
	Origin   string // where the bytes came from, for the draft's preview
	Size     int
}

// describe is the file as the person approving the draft reads it: the name
// the recipient will see, the size, and where it came from.
func (f outboundFile) describe() string {
	name := f.Filename
	if name == "" || name == "." {
		name = filepath.Base(f.Path)
	}
	return fmt.Sprintf("%s (%s, %s)", plainQuoted(name), readableSize(f.Size), f.Origin)
}

// plainQuoted puts a name or a path in quotes, with line breaks and invisible
// or direction-changing characters spelled out, so it can't pass for another
// part of the preview. Backslashes stay single: they are Windows paths.
func plainQuoted(s string) string {
	return strings.ReplaceAll(strconv.Quote(s), `\\`, `\`)
}

func readableSize(n int) string {
	switch {
	case n >= 1<<20:
		return fmt.Sprintf("%.1f MB", float64(n)/(1<<20))
	case n >= 1<<10:
		return fmt.Sprintf("%.1f KB", float64(n)/(1<<10))
	}
	return fmt.Sprintf("%d bytes", n)
}

// outboxFile opens a file inside the configured outbox folder. Links are
// followed first, on the folder and on the file, so one that sits in the folder
// and points out of it is refused like any other file outside. The file is then
// opened through os.Root, which never leaves the folder, not even through a link
// swapped in since or a Windows junction, which EvalSymlinks does not follow.
func outboxFile(cfg *Config, name string) (*os.File, error) {
	if cfg.OutboxPath == "" {
		return nil, errors.New("no outbox folder is set, so files on this computer can't be sent. " +
			"Set WHATSAPP_OUTBOX_PATH in the bridge's .env to the one folder files may be sent from, " +
			"restart the bridge, and put the file there")
	}
	folder, err := filepath.EvalSymlinks(cfg.OutboxPath)
	if err != nil {
		return nil, fmt.Errorf("the outbox folder (WHATSAPP_OUTBOX_PATH) can't be opened: %w", err)
	}
	if !filepath.IsAbs(name) {
		name = filepath.Join(folder, name)
	}
	// One answer for "outside" and "missing": it says nothing about what
	// exists elsewhere on the computer.
	refused := fmt.Errorf("%s is not a file in the outbox folder %s (WHATSAPP_OUTBOX_PATH). "+
		"Only files in that folder can be sent; ask the person to put it there", plainQuoted(name), plainQuoted(folder))
	file, err := filepath.EvalSymlinks(name)
	if err != nil {
		return nil, refused
	}
	rel, err := filepath.Rel(folder, file)
	if err != nil || !filepath.IsLocal(rel) {
		return nil, refused
	}
	root, err := os.OpenRoot(folder)
	if err != nil {
		return nil, fmt.Errorf("the outbox folder (WHATSAPP_OUTBOX_PATH) can't be opened: %w", err)
	}
	defer root.Close()
	f, err := openRegular(rel, root.Stat, root.Open)
	if err != nil {
		return nil, fmt.Errorf("%w (%v)", refused, err)
	}
	return f, nil
}

// openRegular opens a file after checking that it is one: opening a pipe would
// wait for someone to write to it.
func openRegular(name string, stat func(string) (os.FileInfo, error), open func(string) (*os.File, error)) (*os.File, error) {
	info, err := stat(name)
	if err != nil {
		return nil, err
	}
	if err := checkRegular(name, info); err != nil {
		return nil, err
	}
	return open(name)
}

func checkRegular(name string, info os.FileInfo) error {
	if info.IsDir() {
		return fmt.Errorf("%q is a directory", name)
	}
	if !info.Mode().IsRegular() {
		return fmt.Errorf("%q is not a regular file", name)
	}
	return nil
}

// readLocalFile reads a file to send. Its type and size are those of the open
// file, checked before any of it is read: a device has no end.
func readLocalFile(f *os.File, sendType string) ([]byte, error) {
	info, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if err := checkRegular(f.Name(), info); err != nil {
		return nil, err
	}
	if err := checkSizeLimit(sendType, "", int(info.Size())); err != nil {
		return nil, err
	}
	// One byte past the limit is enough for checkSizeLimit to refuse a file
	// that grew since.
	return io.ReadAll(io.LimitReader(f, fetchCeiling(sendType)+1))
}

// fullPath is where a path really leads, for the preview.
func fullPath(path string) string {
	if abs, err := filepath.Abs(path); err == nil {
		path = abs
	}
	if resolved, err := filepath.EvalSymlinks(path); err == nil {
		path = resolved
	}
	return path
}

// fileSourceCount reports how many of the input modes the caller used.
// Exactly one is valid; the count is what lets "none" and "more than one" give
// different messages.
func fileSourceCount(req createDraftRequest) int {
	n := 0
	for _, src := range []string{req.FilePath, req.FileBase64, req.FileURL, req.OutboxFile} {
		if src != "" {
			n++
		}
	}
	return n
}

// fetchCeiling is the size limit applied while a file_url download streams,
// chosen before the content type is known. It is deliberately the most
// permissive limit that could apply: checkSizeLimit below applies the exact one
// once resolveMIME has run.
func fetchCeiling(sendType string) int64 {
	if sendType == "audio" {
		return maxAudioBytes
	}
	return maxDocumentBytes
}

// materializeOutboundFile writes the draft's bytes to disk and reports what to
// store on the draft row.
//
// outbox_file is file_path limited to one folder, for the MCP tools (see
// createDraftRequest). The other three modes each cover a client the others
// cannot. A local stdio client can name a path on this machine. A remote client (claude.ai) has no
// filesystem here, so small generated content arrives inline as base64 — but
// base64 crosses the model's context, which caps out around a hundred
// kilobytes. file_url is how anything larger gets here: the bridge fetches it
// itself, which is why fetch_url.go exists and why its address guard is not
// optional.
func materializeOutboundFile(ctx context.Context, cfg *Config, draftID string, req createDraftRequest) (outboundFile, error) {
	var data []byte
	var nameHint, origin string

	switch {
	case fileSourceCount(req) > 1:
		return outboundFile{}, fmt.Errorf("pass exactly one of file_path, file_base64, file_url or outbox_file")

	case req.FilePath != "" || req.OutboxFile != "":
		var f *os.File
		var err error
		if req.OutboxFile != "" {
			f, err = outboxFile(cfg, req.OutboxFile)
		} else {
			f, err = openRegular(filepath.Clean(req.FilePath), os.Stat, os.Open)
		}
		if err != nil {
			return outboundFile{}, fmt.Errorf("file_path: %w", err)
		}
		defer f.Close()
		data, err = readLocalFile(f, req.SendType)
		if err != nil {
			return outboundFile{}, fmt.Errorf("file_path: %w", err)
		}
		path := f.Name() // for an outbox file, already the full path it was opened by
		nameHint = filepath.Base(path)
		if req.OutboxFile == "" {
			path = fullPath(path)
		}
		origin = "from " + plainQuoted(path)

	case req.FileBase64 != "":
		var err error
		data, err = base64.StdEncoding.DecodeString(req.FileBase64)
		if err != nil {
			return outboundFile{}, fmt.Errorf("file_base64 is not valid base64: %w", err)
		}
		nameHint = req.Filename
		origin = "content given with the request"

	case req.FileURL != "":
		var err error
		// The zero fetcher is the guarded one; see the type's doc comment.
		data, nameHint, err = fetchRemoteFile(ctx, req.FileURL, fetchCeiling(req.SendType), fetcher{})
		if err != nil {
			return outboundFile{}, err
		}
		origin = "downloaded from file_url"

	default:
		return outboundFile{}, fmt.Errorf(
			"file_path, file_base64, file_url or outbox_file required for send_type=%q", req.SendType)
	}

	if len(data) == 0 {
		return outboundFile{}, fmt.Errorf("the file is empty")
	}
	if req.Filename != "" {
		nameHint = req.Filename
	}

	mimeType := resolveMIME(req.MediaMIME, nameHint, data)
	if err := checkSizeLimit(req.SendType, mimeType, len(data)); err != nil {
		return outboundFile{}, err
	}

	dir := outboundDir(cfg)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return outboundFile{}, fmt.Errorf("creating outbound dir: %w", err)
	}

	ext := filepath.Ext(nameHint)
	if ext == "" {
		if exts, _ := mime.ExtensionsByType(mimeType); len(exts) > 0 {
			ext = exts[0]
		}
	}
	out := filepath.Join(dir, draftID+ext)
	if err := os.WriteFile(out, data, 0o600); err != nil {
		return outboundFile{}, fmt.Errorf("writing outbound file: %w", err)
	}
	return outboundFile{Path: out, MIME: mimeType, Filename: nameHint, Origin: origin, Size: len(data)}, nil
}

// resolveMIME picks the most trustworthy answer available: an explicit
// caller-supplied type, then the filename extension, then content sniffing.
// Sniffing is last because it returns application/octet-stream for plenty of
// real formats, which would push files that are really images down the
// document path.
func resolveMIME(explicit, nameHint string, data []byte) string {
	if explicit != "" {
		return strings.ToLower(strings.TrimSpace(explicit))
	}
	if ext := filepath.Ext(nameHint); ext != "" {
		if byExt := mime.TypeByExtension(ext); byExt != "" {
			return strings.ToLower(byExt)
		}
	}
	return strings.ToLower(http.DetectContentType(data))
}

func checkSizeLimit(sendType, mimeType string, size int) error {
	limit := maxDocumentBytes
	label := "documento"
	switch {
	case sendType == "audio":
		limit, label = maxAudioBytes, "audio"
	case strings.HasPrefix(mimeType, "image/"):
		limit, label = maxImageBytes, "imagen"
	}
	if size > limit {
		return fmt.Errorf("el %s pesa %d bytes y WhatsApp acepta hasta %d", label, size, limit)
	}
	return nil
}

// pickMediaType maps a draft onto one of whatsmeow's four upload kinds.
//
// Split out from buildMediaMessage so it can be tested without a live
// client: the branch that decides whether a JPEG becomes a photo or a
// document is exactly the one worth having tests on, and it is unreachable
// in a unit test if it only exists inline next to a network call.
//
// as_document deliberately wins over the MIME type. WhatsApp recompresses
// anything sent as an image, so "send this receipt as a document" has to be
// able to override what the bytes look like.
func pickMediaType(sendType, mimeType string, asDocument bool) whatsmeow.MediaType {
	if sendType == "audio" {
		return whatsmeow.MediaAudio
	}
	if asDocument {
		return whatsmeow.MediaDocument
	}
	switch {
	case strings.HasPrefix(mimeType, "image/"):
		return whatsmeow.MediaImage
	case strings.HasPrefix(mimeType, "video/"):
		return whatsmeow.MediaVideo
	default:
		return whatsmeow.MediaDocument
	}
}

// mediaMessageOpts carries the per-draft choices confirm needs. Grouped into
// a struct because threading six positional arguments through a build
// function is how the wrong bool ends up in the wrong slot.
type mediaMessageOpts struct {
	SendType   string // "file" | "audio"
	Path       string
	MIME       string
	Filename   string
	Caption    string
	AsDocument bool // force the document path even for an image
	VoiceNote  bool // render as PTT rather than an audio attachment
	FFmpegBin  string
}

// buildMediaMessage uploads the draft's bytes and returns the protobuf to
// send. This is the only function here that touches the network, and it is
// called exclusively from the confirm handler.
func buildMediaMessage(ctx context.Context, cli *whatsmeow.Client, o mediaMessageOpts) (*waE2E.Message, error) {
	path := o.Path
	mimeType := o.MIME

	// A voice note has to be Opus/Ogg. Transcode only when it is not already,
	// so a correctly-formatted file never pays for ffmpeg — and a deployment
	// without ffmpeg can still send those.
	if o.SendType == "audio" && o.VoiceNote && !opusOggMIMEs[mimeType] {
		converted, err := transcodeToOpusOgg(ctx, o.FFmpegBin, path)
		if err != nil {
			return nil, err
		}
		defer os.Remove(converted)
		path = converted
		mimeType = "audio/ogg; codecs=opus"
	}

	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("reading draft file: %w", err)
	}

	mediaType := pickMediaType(o.SendType, mimeType, o.AsDocument)

	up, err := cli.Upload(ctx, data, mediaType)
	if err != nil {
		return nil, fmt.Errorf("uploading media: %w", err)
	}

	switch mediaType {
	case whatsmeow.MediaImage:
		return &waE2E.Message{ImageMessage: &waE2E.ImageMessage{
			Caption:       nonEmpty(o.Caption),
			Mimetype:      proto.String(mimeType),
			URL:           proto.String(up.URL),
			DirectPath:    proto.String(up.DirectPath),
			MediaKey:      up.MediaKey,
			FileEncSHA256: up.FileEncSHA256,
			FileSHA256:    up.FileSHA256,
			FileLength:    proto.Uint64(up.FileLength),
		}}, nil

	case whatsmeow.MediaVideo:
		return &waE2E.Message{VideoMessage: &waE2E.VideoMessage{
			Caption:       nonEmpty(o.Caption),
			Mimetype:      proto.String(mimeType),
			URL:           proto.String(up.URL),
			DirectPath:    proto.String(up.DirectPath),
			MediaKey:      up.MediaKey,
			FileEncSHA256: up.FileEncSHA256,
			FileSHA256:    up.FileSHA256,
			FileLength:    proto.Uint64(up.FileLength),
		}}, nil

	case whatsmeow.MediaAudio:
		return &waE2E.Message{AudioMessage: &waE2E.AudioMessage{
			Mimetype:      proto.String(mimeType),
			PTT:           proto.Bool(o.VoiceNote),
			URL:           proto.String(up.URL),
			DirectPath:    proto.String(up.DirectPath),
			MediaKey:      up.MediaKey,
			FileEncSHA256: up.FileEncSHA256,
			FileSHA256:    up.FileSHA256,
			FileLength:    proto.Uint64(up.FileLength),
		}}, nil

	default:
		name := o.Filename
		if name == "" {
			name = filepath.Base(o.Path)
		}
		return &waE2E.Message{DocumentMessage: &waE2E.DocumentMessage{
			Caption:       nonEmpty(o.Caption),
			FileName:      proto.String(name),
			Mimetype:      proto.String(mimeType),
			URL:           proto.String(up.URL),
			DirectPath:    proto.String(up.DirectPath),
			MediaKey:      up.MediaKey,
			FileEncSHA256: up.FileEncSHA256,
			FileSHA256:    up.FileSHA256,
			FileLength:    proto.Uint64(up.FileLength),
		}}, nil
	}
}

// nonEmpty returns nil for an empty caption rather than a pointer to "".
// WhatsApp renders an empty-string caption as a blank line under the media.
func nonEmpty(s string) *string {
	if s == "" {
		return nil
	}
	return proto.String(s)
}

// transcodeToOpusOgg converts any ffmpeg-readable audio into the one format
// WhatsApp accepts for voice notes. Mirrors the ogg → wav call in whisper.go,
// including reusing its binary lookup, so there is a single answer to "where
// is ffmpeg" across the project.
func transcodeToOpusOgg(ctx context.Context, ffmpegBin, src string) (string, error) {
	if ffmpegBin == "" {
		ffmpegBin = "ffmpeg"
	}
	if _, err := exec.LookPath(ffmpegBin); err != nil {
		return "", fmt.Errorf(
			"las notas de voz requieren Opus/Ogg y el archivo no lo es; ffmpeg %q no esta en el PATH (%s, o define WHATSAPP_FFMPEG_BIN_PATH). "+
				"Envialo con voice_note=false para mandarlo como audio adjunto sin convertir",
			ffmpegBin, ffmpegInstallHint())
	}

	dst := strings.TrimSuffix(src, filepath.Ext(src)) + ".voice.ogg"
	cmd := exec.CommandContext(ctx, ffmpegBin,
		"-y",
		"-i", src,
		"-vn",      // discard any cover art; a video stream breaks the ogg
		"-ac", "1", // WhatsApp voice notes are mono
		"-ar", "48000", // Opus's native rate; anything else gets resampled anyway
		"-c:a", "libopus",
		"-b:a", "32k", // what the WhatsApp client itself records at
		dst,
	)
	if out, err := cmd.CombinedOutput(); err != nil {
		return "", fmt.Errorf("ffmpeg no pudo convertir a Opus/Ogg: %w (%s)", err, strings.TrimSpace(string(out)))
	}
	return dst, nil
}

// removeOutboundFile deletes a draft's bytes. Errors are returned rather than
// swallowed so callers can log them; a leaked file is harmless but silently
// leaking every abandoned draft is not.
func removeOutboundFile(path string) error {
	if path == "" {
		return nil
	}
	if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
		return err
	}
	return nil
}
