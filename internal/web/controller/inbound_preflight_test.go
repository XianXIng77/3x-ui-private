package controller

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"

	"github.com/mhsanaei/3x-ui/v3/internal/database"
	"github.com/mhsanaei/3x-ui/v3/internal/database/dbtest"
	"github.com/mhsanaei/3x-ui/v3/internal/database/model"
	"github.com/mhsanaei/3x-ui/v3/internal/web/locale"
)

func TestPreflightInputValidatesNodeDomainAndPublicIP(t *testing.T) {
	base := preflightInput{
		Domain:       "sg-01.example.com",
		Port:         8443,
		IP:           "8.8.8.8",
		Email:        "ops@example.com",
		Token:        "demo-cloudflare-token-0001",
		Digest:       strings.Repeat("a", 64),
		Confirmed:    true,
		Confirmation: "sg-01.example.com",
	}
	if !base.valid("panel.example.com", "start") {
		t.Fatal("valid start input rejected")
	}
	if !(preflightInput{Domain: base.Domain, Port: base.Port, IP: base.IP, Token: base.Token}).valid("panel.example.com", "preview") {
		t.Fatal("valid preview input rejected")
	}
	cases := []struct {
		name string
		edit func(*preflightInput)
		op   string
	}{
		{"panel host reused as node domain", func(in *preflightInput) { in.Domain = "panel.example.com" }, "preview"},
		{"two-label domain", func(in *preflightInput) { in.Domain = "example.com" }, "preview"},
		{"private IP", func(in *preflightInput) { in.IP = "10.0.0.1" }, "preview"},
		{"documentation IP", func(in *preflightInput) { in.IP = "192.0.2.10" }, "preview"},
		{"short token", func(in *preflightInput) { in.Token = "short" }, "preview"},
		{"port out of range", func(in *preflightInput) { in.Port = 65536 }, "preview"},
		{"overlong email", func(in *preflightInput) { in.Email = strings.Repeat("a", 250) + "@x.io" }, "preview"},
		{"start without consent", func(in *preflightInput) { in.Confirmed = false }, "start"},
		{"start with malformed digest", func(in *preflightInput) { in.Digest = "not-a-digest" }, "start"},
		{"start with wrong overwrite confirmation", func(in *preflightInput) { in.Confirmation = "other.example.com" }, "start"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			in := base
			tc.edit(&in)
			if in.valid("panel.example.com", tc.op) {
				t.Fatalf("input was accepted: %+v", in)
			}
		})
	}
}

func newPreflightTestEngine(t *testing.T, call func(context.Context, string, preflightInput) (preflightReply, error)) *gin.Engine {
	t.Helper()
	gin.SetMode(gin.TestMode)
	dbDir := t.TempDir()
	t.Setenv("XUI_DB_FOLDER", dbDir)
	dbtest.InitDB(t, filepath.Join(dbDir, "x-ui.db"))
	if err := database.GetDB().Create(&model.Setting{Key: "webDomain", Value: "panel.example.com"}).Error; err != nil {
		t.Fatalf("seed webDomain: %v", err)
	}
	engine := gin.New()
	engine.Use(func(c *gin.Context) {
		c.Set("I18n", func(_ locale.I18nType, key string, _ ...string) string { return key })
		c.Next()
	})
	g := engine.Group("/panel/api/inbounds")
	g.GET("/preflight", preflightHandler("history", call))
	g.POST("/preflight/preview", preflightHandler("preview", call))
	g.POST("/preflight/start", preflightHandler("start", call))
	return engine
}

func TestPreflightHandlerSeparatesPanelDomainAndWorkerErrors(t *testing.T) {
	validBody := `{"domain":"sg-01.example.com","port":8443,"ip":"8.8.8.8","email":"","token":"demo-cloudflare-token-0001"}`
	startBody := `{"domain":"sg-01.example.com","port":8443,"ip":"8.8.8.8","email":"","token":"demo-cloudflare-token-0001","digest":"` +
		strings.Repeat("a", 64) + `","confirmed":true,"confirmation":""}`

	type callRecord struct {
		op  string
		in  preflightInput
		hit bool
	}
	var called callRecord
	reply := preflightReply{}
	var callErr error
	engine := newPreflightTestEngine(t, func(_ context.Context, op string, in preflightInput) (preflightReply, error) {
		called = callRecord{op: op, in: in, hit: true}
		return reply, callErr
	})

	do := func(method, path, body, contentType string) *httptest.ResponseRecorder {
		called = callRecord{}
		req := httptest.NewRequest(method, path, strings.NewReader(body))
		if contentType != "" {
			req.Header.Set("Content-Type", contentType)
		}
		w := httptest.NewRecorder()
		engine.ServeHTTP(w, req)
		return w
	}

	t.Run("rejects the panel domain before calling the worker", func(t *testing.T) {
		body := strings.Replace(validBody, "sg-01.example.com", "panel.example.com", 1)
		w := do(http.MethodPost, "/panel/api/inbounds/preflight/preview", body, "application/json")
		if w.Code != http.StatusBadRequest || called.hit {
			t.Fatalf("status = %d hit = %v body = %s", w.Code, called.hit, w.Body.String())
		}
		if got := w.Header().Get("Cache-Control"); got != "no-store" {
			t.Fatalf("Cache-Control = %q, want no-store", got)
		}
	})

	t.Run("rejects the request host reused as node domain", func(t *testing.T) {
		req := httptest.NewRequest(http.MethodPost, "/panel/api/inbounds/preflight/preview", strings.NewReader(validBody))
		req.Host = "sg-01.example.com"
		req.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		engine.ServeHTTP(w, req)
		if w.Code != http.StatusBadRequest || called.hit {
			t.Fatalf("status = %d hit = %v body = %s", w.Code, called.hit, w.Body.String())
		}
	})

	t.Run("rejects non-JSON and invalid bodies", func(t *testing.T) {
		for _, tc := range []struct{ body, contentType string }{
			{validBody, "text/plain"},
			{`{"domain":"example.com"}`, "application/json"},
			{`not-json`, "application/json"},
			{`{"domain":`, "application/json"},
			{`{"domain":"sg-01.example.com","port":0,"ip":"8.8.8.8","token":"demo-cloudflare-token-0001"}`, "application/json"},
		} {
			w := do(http.MethodPost, "/panel/api/inbounds/preflight/preview", tc.body, tc.contentType)
			if w.Code != http.StatusBadRequest || called.hit {
				t.Fatalf("%q -> status = %d hit = %v", tc.contentType, w.Code, called.hit)
			}
		}
	})

	t.Run("forwards preview and returns the plan", func(t *testing.T) {
		reply = preflightReply{Plan: &preflightPlan{Digest: strings.Repeat("b", 64), Overwrite: true, OldIP: "1.1.1.1"}}
		defer func() { reply = preflightReply{} }()
		w := do(http.MethodPost, "/panel/api/inbounds/preflight/preview", validBody, "application/json")
		if w.Code != http.StatusOK || called.op != "preview" || called.in.Token != "demo-cloudflare-token-0001" {
			t.Fatalf("status = %d call = %+v body = %s", w.Code, called, w.Body.String())
		}
		if !strings.Contains(w.Body.String(), `"oldIp":"1.1.1.1"`) {
			t.Fatalf("response missing plan: %s", w.Body.String())
		}
	})

	t.Run("forwards start and history", func(t *testing.T) {
		reply = preflightReply{Tasks: []preflightTask{{ID: "task-1", Domain: "sg-01.example.com", State: "running", Step: "dns"}}}
		defer func() { reply = preflightReply{} }()
		w := do(http.MethodPost, "/panel/api/inbounds/preflight/start", startBody, "application/json")
		if w.Code != http.StatusOK || called.op != "start" || called.in.Confirmation != "" {
			t.Fatalf("status = %d call = %+v body = %s", w.Code, called, w.Body.String())
		}
		if !strings.Contains(w.Body.String(), `"id":"task-1"`) {
			t.Fatalf("response missing tasks: %s", w.Body.String())
		}
		w = do(http.MethodGet, "/panel/api/inbounds/preflight", "", "")
		if w.Code != http.StatusOK || called.op != "history" {
			t.Fatalf("status = %d call = %+v body = %s", w.Code, called, w.Body.String())
		}
		if called.in.Token != "" {
			t.Fatalf("history forwarded input: %+v", called.in)
		}
	})

	t.Run("returns worker errors as conflicts and transport errors as unavailable", func(t *testing.T) {
		reply = preflightReply{Error: "DNS 记录已变化，请重新确认"}
		w := do(http.MethodPost, "/panel/api/inbounds/preflight/preview", validBody, "application/json")
		if w.Code != http.StatusConflict || !strings.Contains(w.Body.String(), "DNS 记录已变化") {
			t.Fatalf("status = %d body = %s", w.Code, w.Body.String())
		}
		reply = preflightReply{}
		callErr = errors.New("dial unix /run/threeui-domain/control.sock: no such file")
		w = do(http.MethodGet, "/panel/api/inbounds/preflight", "", "")
		if w.Code != http.StatusServiceUnavailable || !strings.Contains(w.Body.String(), "pages.inbounds.preflight.unavailable") {
			t.Fatalf("status = %d body = %s", w.Code, w.Body.String())
		}
		if strings.Contains(w.Body.String(), "dial unix") {
			t.Fatalf("transport error leaked to client: %s", w.Body.String())
		}
		callErr = nil
		w = do(http.MethodPost, "/panel/api/inbounds/preflight/preview", validBody, "application/json")
		if w.Code != http.StatusServiceUnavailable {
			t.Fatalf("missing plan should be unavailable, got %d body = %s", w.Code, w.Body.String())
		}
	})
}

func TestPreflightExchangeSendsSingleRequestLine(t *testing.T) {
	client, server := net.Pipe()
	defer server.Close()
	defer client.Close()

	want := preflightInput{
		Domain:    "sg-01.example.com",
		Port:      8443,
		IP:        "8.8.8.8",
		Token:     "demo-cloudflare-token-0001",
		Digest:    strings.Repeat("c", 64),
		Confirmed: true,
	}
	serverErr := make(chan error, 1)
	go func() {
		defer close(serverErr)
		dec := json.NewDecoder(server)
		var req struct {
			Operation string `json:"operation"`
			preflightInput
		}
		if err := dec.Decode(&req); err != nil {
			serverErr <- err
			return
		}
		if req.Operation != "start" || req.Token != want.Token || !req.Confirmed || req.Digest != want.Digest {
			serverErr <- errors.New("unexpected request payload")
			return
		}
		_, err := server.Write([]byte(`{"tasks":[{"id":"t1","state":"running","step":"dns"}]}` + "\n"))
		serverErr <- err
	}()

	got, err := exchangePreflight(client, "start", want)
	if err != nil {
		t.Fatalf("exchangePreflight: %v", err)
	}
	if err := <-serverErr; err != nil {
		t.Fatalf("worker side: %v", err)
	}
	if len(got.Tasks) != 1 || got.Tasks[0].ID != "t1" || got.Tasks[0].State != "running" {
		t.Fatalf("reply = %+v", got)
	}
}

func TestPreflightExchangeRejectsMalformedWorkerReply(t *testing.T) {
	client, server := net.Pipe()
	defer server.Close()
	defer client.Close()
	go func() {
		buf := make([]byte, 4096)
		_, _ = server.Read(buf)
		_, _ = server.Write([]byte("not-json\n"))
		server.Close()
	}()
	if _, err := exchangePreflight(client, "history", preflightInput{}); err == nil {
		t.Fatal("expected decode error for malformed reply")
	}
}
