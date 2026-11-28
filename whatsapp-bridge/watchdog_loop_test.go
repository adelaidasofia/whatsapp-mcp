package main

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"
)

// fakeLink is a WhatsApp link the watchdog can drive: it starts down (as a
// bridge does when its startup connect fails) and comes up only when a
// reconnect succeeds.
type fakeLink struct {
	mu        sync.Mutex
	paired    bool
	downSince time.Time // zero while connected
	calls     int
	failFirst int // how many reconnects fail before one succeeds
}

func (f *fakeLink) watched() watchedLink {
	return watchedLink{
		downFor: func() time.Duration {
			f.mu.Lock()
			defer f.mu.Unlock()
			if f.downSince.IsZero() {
				return 0
			}
			return time.Since(f.downSince)
		},
		paired: func() bool { f.mu.Lock(); defer f.mu.Unlock(); return f.paired },
		reconnect: func(context.Context) error {
			f.mu.Lock()
			defer f.mu.Unlock()
			f.calls++
			if f.calls <= f.failFirst {
				return errors.New("failed to dial whatsapp web websocket: no such host")
			}
			f.downSince = time.Time{}
			return nil
		},
		connected: func() bool { f.mu.Lock(); defer f.mu.Unlock(); return f.downSince.IsZero() },
	}
}

func (f *fakeLink) snapshot() (calls int, up bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.calls, f.downSince.IsZero()
}

// runFast runs the real loop with millisecond timings until ctx ends.
func runFast(ctx context.Context, f *fakeLink) {
	watchLink(ctx, 2*time.Millisecond, 10*time.Millisecond,
		func(int) time.Duration { return 15 * time.Millisecond }, f.watched())
}

// tickets#3163: the startup connect fails (WhatsApp unreachable), and the
// bridge must keep trying until WhatsApp answers, with no restart by hand.
func TestWatchdogRecoversAfterTheStartupConnectFails(t *testing.T) {
	f := &fakeLink{paired: true, downSince: time.Now(), failFirst: 1}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	go runFast(ctx, f)

	for ctx.Err() == nil {
		if calls, up := f.snapshot(); up {
			if calls != 2 {
				t.Fatalf("link came up after %d reconnects, want 2 (one failed, one succeeded)", calls)
			}
			// Once up, the watchdog leaves it alone.
			time.Sleep(50 * time.Millisecond)
			if calls, _ := f.snapshot(); calls != 2 {
				t.Fatalf("watchdog kept reconnecting a live link: %d calls", calls)
			}
			return
		}
		time.Sleep(time.Millisecond)
	}
	calls, _ := f.snapshot()
	t.Fatalf("link never came back: %d reconnect attempts", calls)
}

// Negative controls: a live link is never touched, and an unpaired bridge is
// left to pairing (reconnecting it would fight the QR loop for the socket).
func TestWatchdogLeavesLiveAndUnpairedLinksAlone(t *testing.T) {
	for name, f := range map[string]*fakeLink{
		"connected": {paired: true},
		"unpaired":  {paired: false, downSince: time.Now()},
	} {
		ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
		runFast(ctx, f)
		cancel()
		if calls, _ := f.snapshot(); calls != 0 {
			t.Fatalf("%s: watchdog made %d reconnect attempts, want 0", name, calls)
		}
	}
}
