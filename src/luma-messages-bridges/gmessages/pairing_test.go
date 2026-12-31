// SPDX-License-Identifier: AGPL-3.0-or-later
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/rs/zerolog"
	"google.golang.org/protobuf/proto"

	"go.mau.fi/mautrix-gmessages/pkg/libgm"
	"go.mau.fi/mautrix-gmessages/pkg/libgm/events"
	"go.mau.fi/mautrix-gmessages/pkg/libgm/gmproto"
)

// Everything in this file is made up: no Google account, cookie, token or
// message, and nothing leaves the test.

var madeUpCookies = map[string]string{"SID": "a", "HSID": "b", "SSID": "c", "APISID": "d", "SAPISID": "e", "OSID": "f"}

func TestChangedCookiesAreKeptOnlyForALinkedAccount(t *testing.T) {
	for _, linked := range []bool{false, true} {
		var out bytes.Buffer
		auth := libgm.NewAuthData()
		auth.SetCookies(madeUpCookies)
		if linked {
			auth.PairingID = uuid.New()
		}
		h := &helper{log: zerolog.Nop(), out: bufio.NewWriter(&out), events: make(chan any, 1), auth: auth}
		h.events <- &events.CookiesUpdated{}
		close(h.events)
		h.dispatchEvents()
		if saved := strings.Contains(out.String(), `"session"`); saved != linked {
			t.Fatalf("linked %v: %s", linked, out.String())
		}
	}
}

// A session saved by the library of September (0.11) still opens, and nothing
// that identifies the link is lost when it is saved again.
func TestASessionSavedByTheLastLibraryStillOpens(t *testing.T) {
	made := libgm.NewAuthData()
	made.SetCookies(madeUpCookies)
	made.TachyonAuthToken, made.TachyonTTL = []byte("token"), 86400
	made.SessionID, made.DestRegID, made.PairingID = uuid.New(), uuid.New(), uuid.New()
	made.Mobile, made.Browser = &gmproto.Device{SourceID: "phone"}, &gmproto.Device{SourceID: "computer"}
	data, err := json.Marshal(made)
	if err != nil {
		t.Fatal(err)
	}
	old := map[string]json.RawMessage{}
	if err := json.Unmarshal(data, &old); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"dest_phone_id", "dest_paired_at"} {
		delete(old, name) // not known in September
	}
	old["tachyon_expiry"] = json.RawMessage(`"0001-01-01T00:00:00Z"`)
	data, _ = json.Marshal(old)

	opened := &libgm.AuthData{}
	if err := json.Unmarshal(data, opened); err != nil {
		t.Fatal(err)
	}
	if opened.SessionID != made.SessionID || opened.DestRegID != made.DestRegID || opened.PairingID != made.PairingID ||
		string(opened.TachyonAuthToken) != "token" || !opened.HasCookies() || !opened.IsGoogleAccount() ||
		!bytes.Equal(opened.RequestCrypto.AESKey, made.RequestCrypto.AESKey) || opened.RefreshKey == nil ||
		!proto.Equal(opened.Mobile, made.Mobile) || !proto.Equal(opened.Browser, made.Browser) {
		t.Fatalf("lost something: %s", data)
	}
}

func TestALinkThatIsGoneAsksForSigningIn(t *testing.T) {
	for err, want := range map[error]bool{
		fmt.Errorf("%w: again", libgm.ErrPairingKeysRejected):       true,
		fmt.Errorf("%w: again", libgm.ErrPairingPermissionDenied):   true,
		events.ErrInvalidCredentials:                                true,
		errors.New("http 401 while polling"):                        true,
		context.DeadlineExceeded:                                    false,
		errors.New("failed to refresh auth token: network is down"): false,
	} {
		if signedOut(err) != want {
			t.Errorf("%v: %v, want %v", err, !want, want)
		}
	}
}
