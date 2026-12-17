package controller

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/netip"
	"regexp"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/mhsanaei/3x-ui/v3/internal/web/service"
)

type preflightInput struct {
	Domain       string `json:"domain"`
	Port         int    `json:"port"`
	IP           string `json:"ip"`
	Email        string `json:"email"`
	Token        string `json:"token"`
	Digest       string `json:"digest"`
	Confirmed    bool   `json:"confirmed"`
	Confirmation string `json:"confirmation"`
}

// Only these fields can leave the worker. Never proxy its raw response,
// subprocess output, request body, or the stored Cloudflare credentials.
type preflightTask struct {
	ID      string           `json:"id"`
	Domain  string           `json:"domain"`
	Port    int              `json:"port"`
	IP      string           `json:"ip"`
	Started int64            `json:"started"`
	State   string           `json:"state"`
	Step    string           `json:"step"`
	Done    map[string]int64 `json:"done"`
	Skipped bool             `json:"skipped"`
	Error   string           `json:"error,omitempty"`
}

type preflightPlan struct {
	Digest    string `json:"digest"`
	OldIP     string `json:"oldIp"`
	Overwrite bool   `json:"overwrite"`
	Proxied   bool   `json:"proxied"`
}

type preflightReply struct {
	Plan  *preflightPlan  `json:"plan"`
	Tasks []preflightTask `json:"tasks"`
	Error string          `json:"error"`
}

var (
	preflightLabel  = regexp.MustCompile("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
	preflightToken  = regexp.MustCompile("^[a-zA-Z0-9_.-]{20,256}$")
	preflightDigest = regexp.MustCompile("^[a-f0-9]{64}$")
	// Same IPv4 ranges Python's ipaddress.is_global rejects, so preview and worker agree.
	preflightReservedIPv4 = []netip.Prefix{
		netip.MustParsePrefix("0.0.0.0/8"),
		netip.MustParsePrefix("10.0.0.0/8"),
		netip.MustParsePrefix("100.64.0.0/10"),
		netip.MustParsePrefix("127.0.0.0/8"),
		netip.MustParsePrefix("169.254.0.0/16"),
		netip.MustParsePrefix("172.16.0.0/12"),
		netip.MustParsePrefix("192.0.0.0/29"),
		netip.MustParsePrefix("192.0.0.170/31"),
		netip.MustParsePrefix("192.0.2.0/24"),
		netip.MustParsePrefix("192.168.0.0/16"),
		netip.MustParsePrefix("198.18.0.0/15"),
		netip.MustParsePrefix("198.51.100.0/24"),
		netip.MustParsePrefix("203.0.113.0/24"),
		netip.MustParsePrefix("240.0.0.0/4"),
	}
)

func isPublicPreflightIPv4(ip netip.Addr) bool {
	if !ip.Is4() || ip.IsMulticast() {
		return false
	}
	for _, prefix := range preflightReservedIPv4 {
		if prefix.Contains(ip) {
			return false
		}
	}
	return true
}

func (in preflightInput) valid(host, op string) bool {
	if h, _, err := net.SplitHostPort(host); err == nil {
		host = h
	}
	labels := strings.Split(in.Domain, ".")
	if strings.EqualFold(strings.TrimSuffix(host, "."), in.Domain) || len(in.Domain) > 253 || len(labels) < 3 {
		return false
	}
	for _, label := range labels {
		if !preflightLabel.MatchString(label) {
			return false
		}
	}
	ip, err := netip.ParseAddr(in.IP)
	if err != nil || !isPublicPreflightIPv4(ip) ||
		in.Port < 1 || in.Port > 65535 || !preflightToken.MatchString(in.Token) || len(in.Email) > 254 {
		return false
	}
	return op == "preview" || (in.Confirmed && preflightDigest.MatchString(in.Digest) &&
		(in.Confirmation == "" || in.Confirmation == in.Domain))
}

func callPreflight(ctx context.Context, op string, in preflightInput) (preflightReply, error) {
	var reply preflightReply
	dialer := net.Dialer{Timeout: 2 * time.Second}
	conn, err := dialer.DialContext(ctx, "unix", "/run/threeui-domain/control.sock")
	if err != nil {
		return reply, err
	}
	defer conn.Close()
	return exchangePreflight(conn, op, in)
}

func exchangePreflight(conn net.Conn, op string, in preflightInput) (preflightReply, error) {
	var reply preflightReply
	var err error
	if err = conn.SetDeadline(time.Now().Add(25 * time.Second)); err != nil {
		return reply, err
	}
	err = json.NewEncoder(conn).Encode(struct {
		Operation string `json:"operation"`
		preflightInput
	}{op, in})
	if err != nil {
		return reply, err
	}
	err = json.NewDecoder(io.LimitReader(conn, 128<<10)).Decode(&reply)
	return reply, err
}

func preflightHandler(op string, call func(context.Context, string, preflightInput) (preflightReply, error)) gin.HandlerFunc {
	return func(c *gin.Context) {
		c.Header("Cache-Control", "no-store")
		var in preflightInput
		if op != "history" {
			c.Request.Body = http.MaxBytesReader(c.Writer, c.Request.Body, 4096)
			if c.ContentType() != "application/json" || c.ShouldBindJSON(&in) != nil || !in.valid(c.Request.Host, op) {
				pureJsonMsg(c, http.StatusBadRequest, false, I18nWeb(c, "pages.inbounds.preflight.invalidRequest"))
				return
			}
			var settings service.SettingService
			panel, err := settings.GetWebDomain()
			if err != nil || strings.EqualFold(strings.TrimSuffix(panel, "."), in.Domain) {
				pureJsonMsg(c, http.StatusBadRequest, false, I18nWeb(c, "pages.inbounds.preflight.invalidDomain"))
				return
			}
		}
		reply, err := call(c.Request.Context(), op, in)
		if err != nil || (reply.Error == "" && ((op == "preview" && reply.Plan == nil) || (op != "preview" && reply.Tasks == nil))) {
			pureJsonMsg(c, http.StatusServiceUnavailable, false, I18nWeb(c, "pages.inbounds.preflight.unavailable"))
			return
		}
		if reply.Error != "" {
			pureJsonMsg(c, http.StatusConflict, false, reply.Error)
			return
		}
		if op == "preview" {
			jsonObj(c, reply.Plan, nil)
			return
		}
		jsonObj(c, reply.Tasks, nil)
	}
}
