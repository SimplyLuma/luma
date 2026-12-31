// SPDX-License-Identifier: AGPL-3.0-or-later
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strings"
	"sync"
	"testing"

	"github.com/google/uuid"
	"github.com/rs/zerolog"
	"go.mau.fi/util/exhttp"
	"go.mau.fi/util/pblite"
	"google.golang.org/protobuf/proto"

	"go.mau.fi/mautrix-gmessages/pkg/libgm"
	"go.mau.fi/mautrix-gmessages/pkg/libgm/events"
	"go.mau.fi/mautrix-gmessages/pkg/libgm/gmproto"
)

// Everything in this file is made up: no Google account, cookie, token or
// message, and nothing leaves the test (fakeGoogle answers every request).

const (
	madeUpDevice  = "11111111-2222-4333-8444-555555555555"
	noPermission  = "The caller does not have permission"
	tachyonError  = "type.googleapis.com/google.internal.communications.instantmessaging.v1.TachyonError"
	contentPBLite = "application/json+protobuf"
)

var madeUpCookies = map[string]string{"SID": "a", "HSID": "b", "SSID": "c", "APISID": "d", "SAPISID": "e", "OSID": "f"}

type fakeGoogle struct {
	mu     sync.Mutex
	email  string
	signIn string // the body of its 403 to SignInGaia
	asked  []string
	bodies map[string]string
}

func (g *fakeGoogle) RoundTrip(req *http.Request) (*http.Response, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	var body []byte
	if req.Body != nil {
		body, _ = io.ReadAll(req.Body)
	}
	path := req.URL.Path[strings.LastIndex(req.URL.Path, "/")+1:]
	g.asked = append(g.asked, req.URL.Host+" "+path)
	g.bodies[path] = string(body)
	answer := &http.Response{StatusCode: 404, Header: http.Header{"Content-Type": {contentPBLite}}, Request: req}
	text := `[5,"not here"]`
	switch path {
	case "config":
		config, err := pblite.Marshal(&gmproto.Config{ClientVersion: "20261201.00_p0",
			DeviceInfo: &gmproto.Config_DeviceInfo{Email: g.email, DeviceID: madeUpDevice}})
		if err != nil {
			return nil, err
		}
		answer.StatusCode, text = 200, string(config)
		answer.Header.Add("Set-Cookie", "SIDCC=changed; Path=/")
	case "SignInGaia":
		answer.StatusCode, text = 403, g.signIn
	}
	answer.Body = io.NopCloser(strings.NewReader(text))
	return answer, nil
}

// signIn runs one sign-in against a made-up Google and returns what Messages
// was told, the journal, and what Google was asked.
func signIn(t *testing.T, google *fakeGoogle) (said []map[string]any, journal string) {
	t.Helper()
	google.bodies = map[string]string{}
	var out, log bytes.Buffer
	settings := exhttp.SensibleClientSettings
	settings.TransportOverride = func(exhttp.ClientSettings) http.RoundTripper { return google }
	h := &helper{log: zerolog.New(&log), out: bufio.NewWriter(&out), events: make(chan any, 64), http: settings}
	h.pair(madeUpCookies)
	close(h.events)
	h.dispatchEvents() // what libgm reported meanwhile
	for _, line := range strings.Split(strings.TrimSpace(out.String()), "\n") {
		event := map[string]any{}
		if err := json.Unmarshal([]byte(line), &event); err != nil {
			t.Fatalf("%q: %v", line, err)
		}
		said = append(said, event)
	}
	return said, log.String()
}

var anyNumber = regexp.MustCompile(`[0-9]`)

func TestARefusedSignInSaysWhichRefusalItIs(t *testing.T) {
	refusal := func(detail string) string { return fmt.Sprintf(`[7,%q%s]`, noPermission, detail) }
	for name, test := range map[string]struct{ body, code string }{
		"Google wants its page's check":    {refusal(fmt.Sprintf(`,[[%q,[49]]]`, tachyonError)), "refused_check"},
		"the account may not":              {refusal(""), "refused_account"},
		"another reason":                   {refusal(fmt.Sprintf(`,[[%q,[12]]]`, tachyonError)), "refused_account"},
		"a detail of a kind we don't know": {refusal(`,[["type.googleapis.com/google.rpc.ErrorInfo","SOMETHING"]]`), "refused_account"},
	} {
		t.Run(name, func(t *testing.T) {
			google := &fakeGoogle{email: "someone@example.com", signIn: test.body}
			said, journal := signIn(t, google)
			if len(said) != 1 || said[0]["event"] != "login.error" {
				t.Fatalf("Messages was told %v", said)
			}
			data := said[0]["data"].(map[string]any)
			message := data["message"].(string)
			if data["code"] != test.code {
				t.Fatalf("code %v, want %s", data["code"], test.code)
			}
			if anyNumber.MatchString(message) || strings.Contains(message, "HTTP") || strings.Contains(message, "permission") ||
				!strings.Contains(message, googlesPage) {
				t.Fatalf("the person reads %q", message)
			}
			if !strings.Contains(journal, `"code":"`+test.code+`"`) {
				t.Fatalf("the journal doesn't tell the two apart: %s", journal)
			}
			// Asked once, and no check made up for it.
			if want := "messages.google.com config|instantmessaging-pa.clients6.google.com SignInGaia"; strings.Join(google.asked, "|") != want {
				t.Fatalf("asked %v", google.asked)
			}
			request := &gmproto.SignInGaiaRequest{}
			if err := pblite.Unmarshal([]byte(google.bodies["SignInGaia"]), request); err != nil {
				t.Fatal(err)
			}
			if request.GetInner().GetBotGuardToken() != nil {
				t.Fatal("the helper answered Google's check")
			}
		})
	}
}

// Google's page names the computer by the identity its settings hand it. The
// helper used to ask for them only after linking, and signed every computer in
// under an identity of nothing but zeros.
func TestTheSignInCarriesTheIdentityGoogleGave(t *testing.T) {
	google := &fakeGoogle{email: "someone@example.com", signIn: `[7,"` + noPermission + `"]`}
	signIn(t, google)
	want := "messages-web-" + strings.ReplaceAll(madeUpDevice, "-", "")
	if !strings.Contains(google.bodies["SignInGaia"], want) {
		t.Fatalf("signed in without %s: %s", want, google.bodies["SignInGaia"])
	}
}

func TestASignInThatIsNoneIsNotCalledARefusal(t *testing.T) {
	google := &fakeGoogle{signIn: `[7,"` + noPermission + `"]`}
	said, _ := signIn(t, google)
	if len(said) != 1 || said[0]["data"].(map[string]any)["code"] != "bad_cookies" {
		t.Fatalf("Messages was told %v", said)
	}
	if len(google.asked) != 1 {
		t.Fatalf("asked %v", google.asked)
	}
}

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
