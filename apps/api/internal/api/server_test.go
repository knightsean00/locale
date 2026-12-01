package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type fakeStore struct {
	rows    []EventRow
	more    bool
	err     error
	lastF   Filter
	pingErr error
}

func (f *fakeStore) Ping(context.Context) error { return f.pingErr }
func (f *fakeStore) City(_ context.Context, slug string) (*City, error) {
	if slug != "testville" {
		return nil, ErrNotFound
	}
	return testCity, nil
}
func (f *fakeStore) Cities(context.Context) ([]*City, error) {
	return []*City{testCity}, f.err
}
func (f *fakeStore) Categories(context.Context) ([]Category, error) {
	return []Category{{"music", "Music"}}, f.err
}
func (f *fakeStore) Events(_ context.Context, fl Filter) ([]EventRow, bool, error) {
	f.lastF = fl
	return f.rows, f.more, f.err
}
func (f *fakeStore) Occurrences(context.Context, int64, int) ([]OccurrenceRow, error) {
	return []OccurrenceRow{{StartsAt: time.Unix(1790000000, 0), TZ: "Europe/Berlin", LocalDate: "2026-09-21", LocalTime: "00:00", TimePrecision: "day"}}, nil
}

func hostileRow() EventRow {
	desc := "**Big** night \U0001F389 <b>out</b>"
	badURL := "https://app.ticketmaster.com/discovery/v2/events/1.json?apikey=SECRET"
	src := `[{"name":"Ticketmaster","url":"https://app.ticketmaster.com/discovery/v2/events/1.json?apikey=SECRET"},
	  {"name":"Timetable","url":"file:var/cache/doc.pdf"},
	  {"name":"Dice","url":"https://dice.fm/event/abc"}]`
	return EventRow{
		EventID: 7, Title: "Gig", EventStatus: "scheduled", Count: 2,
		Times: []time.Time{time.Unix(1790000000, 0), time.Unix(1790000000, 0), time.Unix(1790003600, 0)},
		TZ:    "Europe/Berlin", StartsAt: time.Unix(1790000000, 0), LocalDate: "2026-09-21", LocalTime: "14:53", TimePrecision: "exact",
		PriceState: "unknown", Currency: "EUR", Description: &desc, URL: &badURL, Sources: []byte(src),
	}
}

func newTestServer(fs *fakeStore) (*Server, *[]string) {
	var logs []string
	s := NewServer(fs, NewGeocoder("http://127.0.0.1:1/"), "testville")
	s.logf = func(f string, a ...any) { logs = append(logs, fmt.Sprintf(f, a...)) }
	return s, &logs
}

func get(s *Server, target string) *httptest.ResponseRecorder {
	rec := httptest.NewRecorder()
	s.Handler().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, target, nil))
	return rec
}

func TestNoResponseLeaksKeysOrFilePaths(t *testing.T) {
	fs := &fakeStore{rows: []EventRow{hostileRow()}}
	s, _ := newTestServer(fs)
	for _, target := range []string{"/api/v1/events", "/api/v1/events/7"} {
		rec := get(s, target)
		body := strings.ToLower(rec.Body.String())
		if rec.Code != 200 || strings.Contains(body, "apikey") || strings.Contains(body, "file:") {
			t.Errorf("%s: code=%d body=%s", target, rec.Code, rec.Body.String())
		}
		if !strings.Contains(body, "https://dice.fm/event/abc") {
			t.Errorf("%s: public link dropped: %s", target, body)
		}
	}
}

func TestEventsShape(t *testing.T) {
	fs := &fakeStore{rows: []EventRow{hostileRow()}, more: true}
	s, _ := newTestServer(fs)
	rec := get(s, "/api/v1/events?city=testville&limit=1")
	var out struct {
		Events     []EventItem `json:"events"`
		NextCursor *string     `json:"next_cursor"`
		Count      int         `json:"count"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		t.Fatal(err)
	}
	e := out.Events[0]
	if out.Count != 1 || out.NextCursor == nil || !e.IsSeries || e.URL != nil {
		t.Errorf("unexpected: %+v cursor=%v", e, out.NextCursor)
	}
	if *e.Description != "Big night out" {
		t.Errorf("description = %q", *e.Description)
	}
	if len(e.UpcomingTimes) != 2 {
		t.Errorf("equal times should collapse: %v", e.UpcomingTimes)
	}
	if !strings.HasSuffix(e.Next.StartsAt, "+02:00") {
		t.Errorf("next.starts_at not in city zone: %s", e.Next.StartsAt)
	}
	if e.Venue != nil || e.DistanceM != nil {
		t.Error("venue and distance should be null")
	}
	if fs.lastF.Limit != 1 {
		t.Errorf("limit not passed: %d", fs.lastF.Limit)
	}
}

func TestEventDetailAndErrors(t *testing.T) {
	fs := &fakeStore{rows: []EventRow{hostileRow()}}
	s, _ := newTestServer(fs)
	var item EventItem
	rec := get(s, "/api/v1/events/7")
	if err := json.Unmarshal(rec.Body.Bytes(), &item); err != nil || item.Occurrences == nil || len(*item.Occurrences) != 1 {
		t.Errorf("detail: %v %s", err, rec.Body.String())
	} else if item.Next.TimePrecision != "exact" || (*item.Occurrences)[0].TimePrecision != "day" {
		t.Errorf("time_precision: next %q, occurrence %q", item.Next.TimePrecision, (*item.Occurrences)[0].TimePrecision)
	}

	cases := []struct {
		target string
		code   int
	}{
		{"/api/v1/events/abc", 400},
		{"/api/v1/events?bbox=1", 400},
		{"/api/v1/events?city=nowhere", 400},
		{"/api/v1/cities/nowhere", 404},
		{"/api/v1/cities/testville", 200},
		{"/api/v1/categories", 200},
		{"/healthz", 200},
	}
	for _, c := range cases {
		rec := get(s, c.target)
		if rec.Code != c.code {
			t.Errorf("%s: %d want %d (%s)", c.target, rec.Code, c.code, rec.Body.String())
		}
		if c.code >= 400 && !strings.Contains(rec.Body.String(), `"error"`) {
			t.Errorf("%s: no error body", c.target)
		}
	}

	fs.rows = nil
	if rec := get(s, "/api/v1/events/9"); rec.Code != 404 {
		t.Errorf("missing event: %d", rec.Code)
	}
	fs.err = errors.New(`pq: syntax error near "SELECT secret"`)
	rec = get(s, "/api/v1/events")
	if rec.Code != 500 || strings.Contains(rec.Body.String(), "SELECT") {
		t.Errorf("500 must not leak internals: %s", rec.Body.String())
	}
	fs = &fakeStore{pingErr: errors.New("down")}
	s, _ = newTestServer(fs)
	if rec := get(s, "/healthz"); rec.Code != 503 {
		t.Errorf("health with db down: %d", rec.Code)
	}
}

func TestRequestLogOmitsQueryString(t *testing.T) {
	s, logs := newTestServer(&fakeStore{})
	get(s, "/api/v1/events?lat=51.5321&lon=-0.1233&q=secretvenue")
	get(s, "/api/v1/geocode?q=my+home+street&city=testville")
	if len(*logs) != 2 {
		t.Fatalf("logs = %v", *logs)
	}
	for _, l := range *logs {
		for _, leak := range []string{"51.5321", "-0.1233", "secretvenue", "my", "home", "?"} {
			if strings.Contains(l, leak) {
				t.Errorf("log line %q leaks %q", l, leak)
			}
		}
	}
}

func TestGeocodeHandlerStatuses(t *testing.T) {
	s, _ := newTestServer(&fakeStore{})
	if rec := get(s, "/api/v1/geocode?q=ab&city=testville"); rec.Code != 200 || !strings.Contains(rec.Body.String(), `"places":[]`) {
		t.Errorf("short query: %d %s", rec.Code, rec.Body.String())
	}
	rec := get(s, "/api/v1/geocode?q=abcdef&city=testville")
	if rec.Code != 502 || strings.Contains(rec.Body.String(), "abcdef") {
		t.Errorf("upstream down: %d %s", rec.Code, rec.Body.String())
	}
	s.geo.next = time.Now().Add(time.Hour)
	rec = get(s, "/api/v1/geocode?q=another&city=testville")
	if rec.Code != 429 || rec.Header().Get("Retry-After") == "" {
		t.Errorf("busy: %d", rec.Code)
	}
}

func TestEventsWithoutCity(t *testing.T) {
	fs := &fakeStore{rows: []EventRow{hostileRow()}}
	s, _ := newTestServer(fs)

	if rec := get(s, "/api/v1/events?bbox=1,1,2,2"); rec.Code != 200 || fs.lastF.City != nil || fs.lastF.BBox == nil {
		t.Errorf("bbox without city: %d %s city=%v", rec.Code, rec.Body.String(), fs.lastF.City)
	}
	if rec := get(s, "/api/v1/events"); rec.Code != 200 || fs.lastF.City == nil || fs.lastF.City.Slug != "testville" {
		t.Errorf("no city and no bbox keeps the default city: %d", rec.Code)
	}
	if rec := get(s, "/api/v1/events?bbox=1,1,2,2&city=nope"); rec.Code != 400 {
		t.Errorf("unknown city with bbox: %d", rec.Code)
	}
	if rec := get(s, "/api/v1/events?city=testville&bbox=-50,0,50,60"); rec.Code != 200 {
		t.Errorf("city queries are not size limited: %d", rec.Code)
	}

	rec := get(s, "/api/v1/events?bbox=-50,0,50,60")
	var body map[string]any
	_ = json.Unmarshal(rec.Body.Bytes(), &body)
	if rec.Code != 400 || body["code"] != "bbox_too_large" || body["max_bbox_deg2"] != DefaultMaxBBoxDeg2 || body["error"] == "" {
		t.Errorf("large bbox: %d %s", rec.Code, rec.Body.String())
	}
	s.SetMaxBBoxDeg2(0)
	if rec := get(s, "/api/v1/events?bbox=-50,0,50,60"); rec.Code != 200 {
		t.Errorf("limit off: %d", rec.Code)
	}
}

func TestPointsCarryTZ(t *testing.T) {
	s, _ := newTestServer(&fakeStore{rows: []EventRow{hostileRow()}})
	var list struct {
		Events []struct {
			Next struct{ TZ string }
		}
	}
	_ = json.Unmarshal(get(s, "/api/v1/events").Body.Bytes(), &list)
	if len(list.Events) != 1 || list.Events[0].Next.TZ != "Europe/Berlin" {
		t.Errorf("next tz: %+v", list)
	}
	var item struct{ Occurrences []struct{ TZ string } }
	_ = json.Unmarshal(get(s, "/api/v1/events/7").Body.Bytes(), &item)
	if len(item.Occurrences) != 1 || item.Occurrences[0].TZ != "Europe/Berlin" {
		t.Errorf("occurrence tz: %+v", item)
	}
}

func TestCitiesList(t *testing.T) {
	s, _ := newTestServer(&fakeStore{})
	rec := get(s, "/api/v1/cities")
	var body struct {
		Cities []struct {
			Slug, Name, TZ string
			Center         map[string]float64
			BBox           []float64
		}
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil || rec.Code != 200 || len(body.Cities) != 1 {
		t.Fatalf("%d %s", rec.Code, rec.Body.String())
	}
	c := body.Cities[0]
	if c.Slug != "testville" || c.TZ != "Europe/Berlin" || len(c.BBox) != 4 || c.BBox[0] != 9 || len(c.Center) != 2 {
		t.Errorf("city = %+v", c)
	}
}

func TestGeocodeHandlerWithoutCity(t *testing.T) {
	s, _ := newTestServer(&fakeStore{})
	if rec := get(s, "/api/v1/geocode?q=ab"); rec.Code != 200 {
		t.Errorf("no city: %d", rec.Code)
	}
	if rec := get(s, "/api/v1/geocode?q=ab&lat=1"); rec.Code != 400 {
		t.Errorf("lat without lon: %d", rec.Code)
	}
	if rec := get(s, "/api/v1/geocode?q=ab&lat=1&lon=999"); rec.Code != 400 {
		t.Errorf("lon out of range: %d", rec.Code)
	}
	if rec := get(s, "/api/v1/geocode?q=ab&lat=51.5&lon=-0.1"); rec.Code != 200 {
		t.Errorf("with bias: %d", rec.Code)
	}
	if rec := get(s, "/api/v1/geocode?q=ab&city=nope"); rec.Code != 400 {
		t.Errorf("unknown city: %d", rec.Code)
	}
}

func TestEventsRadiusWithoutCity(t *testing.T) {
	fs := &fakeStore{rows: []EventRow{hostileRow()}}
	s, _ := newTestServer(fs)
	if rec := get(s, "/api/v1/events?lat=40.7&lon=-74&max_distance_m=2000"); rec.Code != 200 || fs.lastF.City != nil || fs.lastF.MaxDistM == nil {
		t.Errorf("radius without city: %d city=%v", rec.Code, fs.lastF.City)
	}
	if rec := get(s, "/api/v1/events?lat=40.7&lon=-74&max_distance_m=50001"); rec.Code != 400 {
		t.Errorf("huge radius: %d", rec.Code)
	}
	if rec := get(s, "/api/v1/events?lat=40.7&lon=-74&sort=near"); rec.Code != 200 || fs.lastF.City == nil {
		t.Errorf("lat/lon alone keeps the default city: %d", rec.Code)
	}
	if rec := get(s, "/api/v1/events?city=testville&lat=40.7&lon=-74&max_distance_m=90000"); rec.Code != 200 || fs.lastF.City == nil {
		t.Errorf("city radius is not capped: %d", rec.Code)
	}
}

func TestServerPassesStartedGrace(t *testing.T) {
	fs := &fakeStore{}
	s, _ := newTestServer(fs)
	s.SetStartedGrace(10 * time.Minute)
	for _, path := range []string{"/api/v1/events", "/api/v1/events/7"} {
		fs.lastF = Filter{}
		rec := httptest.NewRecorder()
		s.Handler().ServeHTTP(rec, httptest.NewRequest("GET", path, nil))
		if fs.lastF.Grace != 10*time.Minute {
			t.Errorf("%s: grace = %v", path, fs.lastF.Grace)
		}
	}
}
