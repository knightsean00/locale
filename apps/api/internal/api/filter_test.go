package api

import (
	"net/url"
	"strings"
	"testing"
	"time"
)

var testCity = &City{Slug: "testville", TZ: "Europe/Berlin", BBox: [4]float64{9, 9, 11, 11}, Area: []byte{1}}

func parse(t *testing.T, qs string) (Filter, error) {
	t.Helper()
	v, err := url.ParseQuery(qs)
	if err != nil {
		t.Fatal(err)
	}
	return ParseFilter(v, testCity, time.Date(2026, 10, 5, 12, 0, 0, 0, time.UTC), 0)
}

func parseNoCity(t *testing.T, qs string, maxBBox float64) (Filter, error) {
	t.Helper()
	v, err := url.ParseQuery(qs)
	if err != nil {
		t.Fatal(err)
	}
	return ParseFilter(v, nil, time.Date(2026, 10, 5, 12, 0, 0, 0, time.UTC), maxBBox)
}

func TestParseFilterNoCityLocalBounds(t *testing.T) {
	f, err := parseNoCity(t, "bbox=1,1,2,2&from=2026-10-06&to=2026-10-07T18:30", 4)
	if err != nil {
		t.Fatal(err)
	}
	if !f.FromLocal || !f.ToLocal || f.From.Format(localLayout) != "2026-10-06T00:00:00" || f.To.Format(localLayout) != "2026-10-07T18:30:00" {
		t.Errorf("local bounds: %+v", f)
	}
	// only from: runs to the horizon
	if f, _ = parseNoCity(t, "bbox=1,1,2,2&from=2026-10-06", 4); f.To.Format("2006-01-02") != "2027-10-05" {
		t.Errorf("default to: %+v", f)
	}
	// an RFC 3339 instant stays an instant
	if f, _ = parseNoCity(t, "bbox=1,1,2,2&from=2026-10-06T10:00:00%2B02:00", 4); f.FromLocal || f.ToLocal || !f.From.Equal(time.Date(2026, 10, 6, 8, 0, 0, 0, time.UTC)) {
		t.Errorf("instant: %+v", f)
	}
	// a city keeps reading local forms in its own zone
	if f, _ = parse(t, "from=2026-10-06"); f.FromLocal {
		t.Errorf("city filter must not use per-occurrence time: %+v", f)
	}
}

func TestParseFilterBBoxLimit(t *testing.T) {
	_, err := parseNoCity(t, "bbox=-3,50,1,52", 4) // 8 deg2
	if tl, ok := err.(bboxTooLarge); !ok || tl.MaxDeg2 != 4 {
		t.Errorf("want bboxTooLarge, got %v", err)
	}
	if _, err := parseNoCity(t, "bbox=-1,51,0.5,52", 4); err != nil {
		t.Errorf("metro box rejected: %v", err)
	}
	if _, err := parseNoCity(t, "bbox=-3,50,1,52", 0); err != nil {
		t.Errorf("limit 0 means off: %v", err)
	}
	if _, err := parse(t, "bbox=-3,50,1,52"); err != nil {
		t.Errorf("a city query is not size limited: %v", err)
	}
}

func TestBuildEventsQueryLocalBounds(t *testing.T) {
	f, _ := parseNoCity(t, "bbox=1,1,2,2&from=2026-10-06&to=2026-10-07", 4)
	sql, args := BuildEventsQuery(f)
	if !strings.Contains(sql, "AT TIME ZONE r.tz) > $2::timestamp") || !strings.Contains(sql, "r.starts_local < $4::timestamp") {
		t.Errorf("local bounds not applied to starts_local:\n%s", sql)
	}
	if args[1] != "2026-10-06T00:00:00" {
		t.Errorf("args = %v", args[:5])
	}
}

func TestParseFilterDefaults(t *testing.T) {
	f, err := parse(t, "")
	if err != nil {
		t.Fatal(err)
	}
	if f.Sort != "soon" || f.Limit != 200 || !f.To.Equal(f.From.AddDate(1, 0, 0)) {
		t.Errorf("bad defaults: %+v", f)
	}
}

func TestParseFilterValid(t *testing.T) {
	f, err := parse(t, "lat=51.5&lon=-0.1&max_distance_m=800&tod_from=18:00&tod_to=24:00&days=2026-10-06,2026-10-07&cats=music,comedy&exclude_cats=networking,free-stuff&free=true&sort=near&limit=9999&from=2026-10-06")
	if err != nil {
		t.Fatal(err)
	}
	if f.Limit != 500 || len(f.Days) != 2 || len(f.Cats) != 2 || len(f.ExcludeCats) != 2 || !f.Free || *f.MaxDistM != 800 {
		t.Errorf("unexpected: %+v", f)
	}
	// a bare date is read in the city zone: midnight Berlin is 22:00 UTC the day before
	if got := f.From.UTC().Format(time.RFC3339); got != "2026-10-05T22:00:00Z" {
		t.Errorf("from = %s", got)
	}
}

func TestParseFilterRejects(t *testing.T) {
	for _, qs := range []string{
		"bbox=1,2,3", "bbox=5,5,1,1", "lat=1", "lat=95&lon=0", "max_distance_m=5", "sort=near", "sort=bogus",
		"tod_from=25:00", "tod_from=24:00", "days=tomorrow", "free=yes", "limit=0", "limit=x", "cursor=!!", "cats=Bad%20Slug", "exclude_cats=Bad%20Slug", "exclude_cats=a,,b",
		"from=2026-10-08&to=2026-10-07", "from=notatime", "from=2028-01-01",
	} {
		if _, err := parse(t, qs); err == nil {
			t.Errorf("%q should be rejected", qs)
		} else if _, ok := err.(badParam); !ok {
			t.Errorf("%q: want badParam, got %T", qs, err)
		}
	}
}

func TestBuildEventsQueryBindsUserInput(t *testing.T) {
	evil := "x'; DROP TABLE event; --"
	f, err := parse(t, "q="+url.QueryEscape(evil)+"&cats=music&days=2026-10-06&lat=1&lon=2&sort=price_asc")
	if err != nil {
		t.Fatal(err)
	}
	sql, args := BuildEventsQuery(f)
	if strings.Contains(sql, "DROP") || strings.Contains(sql, "music") || strings.Contains(sql, "2026-10-06") {
		t.Fatal("user input leaked into SQL text")
	}
	found := false
	for _, a := range args {
		if s, ok := a.(string); ok && strings.Contains(s, "DROP TABLE") {
			found = true
		}
	}
	if !found {
		t.Error("q not bound as a parameter")
	}
}

func TestLikePatternEscapes(t *testing.T) {
	if got := likePattern(`50%_off\`); got != `%50\%\_off\\%` {
		t.Errorf("got %q", got)
	}
}

func TestCursorRoundTrip(t *testing.T) {
	n, err := decodeCursor(encodeCursor(400))
	if err != nil || n != 400 {
		t.Errorf("got %d %v", n, err)
	}
}

func TestParseFilterRanges(t *testing.T) {
	// the test clock is 2026-10-05 12:00 UTC
	day := func(f Filter) string { return f.From.Format("2006-01-02") + ".." + f.To.Format("2006-01-02") }
	cases := []struct {
		qs, want string
	}{
		{"", "2026-10-05..2027-10-05"},
		{"to=2026-10-09", "2026-10-05..2026-10-10"},
		{"from=2026-10-09", "2026-10-09..2027-10-05"},
		{"from=2026-10-09&to=2026-10-09", "2026-10-09..2026-10-10"},
		{"from=2026-10-09&to=2030-01-01", "2026-10-09..2027-10-05"},
		{"from=2026-10-09&to=2026-10-09T18:00", "2026-10-09..2026-10-09"},
	}
	for _, c := range cases {
		f, err := parse(t, c.qs)
		if err != nil {
			t.Errorf("%q: %v", c.qs, err)
			continue
		}
		if got := day(f); got != c.want {
			t.Errorf("%q = %s, want %s", c.qs, got, c.want)
		}
	}

	// a date-only end covers the whole city-local day
	f, _ := parse(t, "from=2026-10-09&to=2026-10-09")
	loc := f.City.Loc()
	if !f.From.Equal(time.Date(2026, 10, 9, 0, 0, 0, 0, loc)) || !f.To.Equal(time.Date(2026, 10, 10, 0, 0, 0, 0, loc)) {
		t.Errorf("one day: %v..%v", f.From, f.To)
	}
	// a capped end is an instant even when it was a local date
	if f, _ = parseNoCity(t, "bbox=1,1,2,2&from=2026-10-09&to=2030-01-01", 4); f.ToLocal || !f.To.Equal(time.Date(2027, 10, 5, 12, 0, 0, 0, time.UTC)) {
		t.Errorf("capped: %+v", f)
	}
	for _, qs := range []string{"from=2026-10-09&to=2026-10-08", "to=2026-10-04", "from=2027-10-06"} {
		if _, err := parse(t, qs); err == nil {
			t.Errorf("%q should be rejected", qs)
		}
	}
}

func TestParseStartedGrace(t *testing.T) {
	for in, want := range map[string]time.Duration{"": DefaultStartedGrace, "45m": 45 * time.Minute, "0s": 0} {
		if got, err := ParseStartedGrace(in); err != nil || got != want {
			t.Errorf("%q: got %v, %v", in, got, err)
		}
	}
	for _, in := range []string{"soon", "-5m", "48h", "30"} {
		if _, err := ParseStartedGrace(in); err == nil {
			t.Errorf("%q should be rejected", in)
		}
	}
}

func TestBuildEventsQueryOverlap(t *testing.T) {
	f, _ := parse(t, "")
	if f.Grace != DefaultStartedGrace {
		t.Errorf("default grace = %v", f.Grace)
	}
	sql, args := BuildEventsQuery(f)
	if !strings.Contains(sql, "r.ends_at_utc > r.starts_at_utc THEN r.ends_at_utc") || strings.Contains(sql, "r.starts_at_utc >= $") {
		t.Errorf("window is not an overlap test:\n%s", sql)
	}
	if args[0] != DefaultStartedGrace.Seconds() {
		t.Errorf("grace arg = %v", args[0])
	}
}
