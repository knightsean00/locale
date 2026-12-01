package api

import (
	"net/url"
	"strings"
)

// PublicURL returns u when it is a public http(s) event page and "" otherwise.
// API endpoints, key-bearing URLs and non-web schemes (file:) never pass.
func PublicURL(u string) string {
	u = strings.TrimSpace(u)
	lower := strings.ToLower(u)
	if strings.Contains(lower, "apikey") || strings.Contains(lower, "api_key") ||
		strings.Contains(lower, "/discovery/v") {
		return ""
	}
	p, err := url.Parse(u)
	if err != nil || (p.Scheme != "http" && p.Scheme != "https") || p.Host == "" || p.User != nil {
		return ""
	}
	for k := range p.Query() {
		if strings.EqualFold(k, "key") {
			return ""
		}
	}
	return u
}
