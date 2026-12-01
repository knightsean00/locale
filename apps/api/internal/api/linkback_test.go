package api

import "testing"

func TestPublicURL(t *testing.T) {
	ok := []string{
		"https://dice.fm/event/6dl8wq-back-then",
		"https://www.meetup.com/some-group/events/316353112/",
		"https://www.ticketmaster.co.uk/event/abc?language=en-us",
	}
	for _, u := range ok {
		if PublicURL(u) != u {
			t.Errorf("rejected %q", u)
		}
	}
	bad := []string{
		"", "file:var/cache/doc.pdf", "file:///etc/passwd",
		"https://app.ticketmaster.com/discovery/v2/events/1.json?apikey=SECRET",
		"https://example.com/e?APIKEY=1", "https://example.com/e?key=1",
		"https://user:pw@example.com/e", "javascript:alert(1)", "/relative/path",
		"https://example.com/discovery/v2/events/1",
	}
	for _, u := range bad {
		if got := PublicURL(u); got != "" {
			t.Errorf("accepted %q", u)
		}
	}
}
