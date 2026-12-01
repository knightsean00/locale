package api

import (
	"fmt"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	defaultLimit = 200
	maxLimit     = 500
	maxDaysList  = 366
	maxCats      = 30
	maxQueryLen  = 100
)

// DefaultStartedGrace is how long an occurrence with no stated end stays
// visible after it starts.
const DefaultStartedGrace = 30 * time.Minute

// maxStartedGrace keeps the grace inside the read_occurrence coarse lower bound.
const maxStartedGrace = 24 * time.Hour

// ParseStartedGrace reads LOCALE_STARTED_GRACE, a Go duration; empty means the default.
func ParseStartedGrace(s string) (time.Duration, error) {
	if s == "" {
		return DefaultStartedGrace, nil
	}
	d, err := time.ParseDuration(s)
	if err != nil || d < 0 || d > maxStartedGrace {
		return 0, fmt.Errorf("LOCALE_STARTED_GRACE must be a duration between 0s and %s", maxStartedGrace)
	}
	return d, nil
}

// maxCitylessRadiusM caps a radius query that has no city to bound it.
const maxCitylessRadiusM = 50000

var (
	reTod  = regexp.MustCompile(`^([01]\d|2[0-3]):[0-5]\d$|^24:00$`)
	reDate = regexp.MustCompile(`^\d{4}-\d{2}-\d{2}$`)
	reSlug = regexp.MustCompile(`^[a-z0-9][a-z0-9-]*$`)
)

var sorts = map[string]bool{"soon": true, "near": true, "price_asc": true, "price_desc": true, "az": true}

type LatLon struct{ Lat, Lon float64 }

// Filter is a validated /events request.
type Filter struct {
	City     *City
	EventID  int64 // restricts to one event (detail endpoint)
	BBox     *[4]float64
	Point    *LatLon
	MaxDistM *int
	From, To time.Time
	// Grace keeps an occurrence with no stated end visible this long after it starts.
	Grace time.Duration
	// With no city, a local date or datetime in from/to has no zone to be read
	// in: From/To then hold the wall clock (as UTC) and these flags say it is
	// compared with each occurrence's own local start.
	FromLocal, ToLocal bool
	TodFrom            string
	TodTo              string
	Days               []string
	Free               bool
	Cats               []string
	ExcludeCats        []string
	Q                  string
	Sort               string
	IncludeOnline      bool
	Limit              int
	Offset             int
}

type badParam string

func (b badParam) Error() string { return string(b) }

func bad(format string, a ...any) error { return badParam(fmt.Sprintf(format, a...)) }

// bboxTooLarge is returned when a bbox covers more than the configured area.
type bboxTooLarge struct{ MaxDeg2 float64 }

func (b bboxTooLarge) Error() string { return "bbox is too large, zoom in" }

// ParseFilter validates query parameters. city is nil for a viewport query
// across cities; maxBBoxDeg2 (0 for no limit) then caps the bbox area.
func ParseFilter(v url.Values, city *City, now time.Time, maxBBoxDeg2 float64) (Filter, error) {
	f := Filter{City: city, Sort: "soon", Limit: defaultLimit, Grace: DefaultStartedGrace}

	if s := v.Get("bbox"); s != "" {
		p, err := floats(s, 4)
		if err != nil || p[0] >= p[2] || p[1] >= p[3] || !validLat(p[1]) || !validLat(p[3]) || !validLon(p[0]) || !validLon(p[2]) {
			return f, bad("bbox must be minLon,minLat,maxLon,maxLat")
		}
		if city == nil && maxBBoxDeg2 > 0 && (p[2]-p[0])*(p[3]-p[1]) > maxBBoxDeg2 {
			return f, bboxTooLarge{MaxDeg2: maxBBoxDeg2}
		}
		f.BBox = &[4]float64{p[0], p[1], p[2], p[3]}
	}

	latS, lonS := v.Get("lat"), v.Get("lon")
	if (latS == "") != (lonS == "") {
		return f, bad("lat and lon must be given together")
	}
	if latS != "" {
		lat, err1 := strconv.ParseFloat(latS, 64)
		lon, err2 := strconv.ParseFloat(lonS, 64)
		if err1 != nil || err2 != nil || !validLat(lat) || !validLon(lon) {
			return f, bad("lat/lon out of range")
		}
		f.Point = &LatLon{lat, lon}
	}

	if s := v.Get("max_distance_m"); s != "" {
		n, err := strconv.Atoi(s)
		if err != nil || n < 0 {
			return f, bad("max_distance_m must be a non-negative integer")
		}
		if f.Point == nil {
			return f, bad("max_distance_m needs lat and lon")
		}
		if city == nil && n > maxCitylessRadiusM {
			return f, bad("max_distance_m must be at most %d without a city", maxCitylessRadiusM)
		}
		f.MaxDistM = &n
	}

	if err := parseRange(&f, v, city, now); err != nil {
		return f, err
	}

	f.TodFrom, f.TodTo = v.Get("tod_from"), v.Get("tod_to")
	for name, s := range map[string]string{"tod_from": f.TodFrom, "tod_to": f.TodTo} {
		if s != "" && !reTod.MatchString(s) {
			return f, bad("%s must be HH:MM", name)
		}
	}
	if f.TodFrom == "24:00" {
		return f, bad("tod_from must be before 24:00")
	}

	if s := v.Get("days"); s != "" {
		for _, d := range strings.Split(s, ",") {
			d = strings.TrimSpace(d)
			if _, err := time.Parse("2006-01-02", d); err != nil || !reDate.MatchString(d) {
				return f, bad("days must be a comma list of YYYY-MM-DD")
			}
			f.Days = append(f.Days, d)
		}
		if len(f.Days) > maxDaysList {
			return f, bad("too many days")
		}
	}

	switch v.Get("free") {
	case "", "false":
	case "true":
		f.Free = true
	default:
		return f, bad("free must be true or false")
	}
	switch v.Get("include_online") {
	case "", "false":
	case "true":
		f.IncludeOnline = true
	default:
		return f, bad("include_online must be true or false")
	}

	var err error
	if f.Cats, err = slugList(v.Get("cats"), "cats"); err != nil {
		return f, err
	}
	if f.ExcludeCats, err = slugList(v.Get("exclude_cats"), "exclude_cats"); err != nil {
		return f, err
	}

	f.Q = strings.TrimSpace(v.Get("q"))
	if len([]rune(f.Q)) > maxQueryLen {
		return f, bad("q is too long")
	}

	if s := v.Get("sort"); s != "" {
		if !sorts[s] {
			return f, bad("sort must be one of soon, near, price_asc, price_desc, az")
		}
		f.Sort = s
	}
	if f.Sort == "near" && f.Point == nil {
		return f, bad("sort=near needs lat and lon")
	}

	if s := v.Get("limit"); s != "" {
		n, err := strconv.Atoi(s)
		if err != nil || n < 1 {
			return f, bad("limit must be a positive integer")
		}
		f.Limit = min(n, maxLimit)
	}
	if s := v.Get("cursor"); s != "" {
		off, err := decodeCursor(s)
		if err != nil {
			return f, bad("invalid cursor")
		}
		f.Offset = off
	}
	return f, nil
}

// parseRange reads from/to. A missing from is now, a missing to is the
// horizon; a date-only to covers its whole day. To is capped at the horizon.
func parseRange(f *Filter, v url.Values, city *City, now time.Time) error {
	horizon := now.AddDate(1, 0, 0)
	f.From, f.To = now, horizon
	if s := v.Get("from"); s != "" {
		t, local, err := parseTime(s, city)
		if err != nil {
			return bad("from must be an ISO 8601 datetime")
		}
		f.From, f.FromLocal = t, local
	}
	if s := v.Get("to"); s != "" {
		t, local, err := parseTime(s, city)
		if err != nil {
			return bad("to must be an ISO 8601 datetime")
		}
		if reDate.MatchString(s) {
			t = t.AddDate(0, 0, 1)
		}
		f.To, f.ToLocal = t, local
	}
	if f.FromLocal == f.ToLocal && !f.To.After(f.From) {
		return bad("to must be after from")
	}
	if f.To.After(horizon) {
		f.To, f.ToLocal = horizon, false
	}
	if !f.From.Before(f.To) && f.FromLocal == f.ToLocal {
		return bad("from must be within one year")
	}
	return nil
}

func slugList(s, name string) ([]string, error) {
	if s == "" {
		return nil, nil
	}
	var out []string
	for _, c := range strings.Split(s, ",") {
		c = strings.TrimSpace(c)
		if !reSlug.MatchString(c) {
			return nil, bad("%s must be a comma list of category slugs", name)
		}
		out = append(out, c)
	}
	if len(out) > maxCats {
		return nil, bad("too many categories in %s", name)
	}
	return out, nil
}

func floats(s string, n int) ([]float64, error) {
	parts := strings.Split(s, ",")
	if len(parts) != n {
		return nil, fmt.Errorf("want %d numbers", n)
	}
	out := make([]float64, n)
	for i, p := range parts {
		f, err := strconv.ParseFloat(strings.TrimSpace(p), 64)
		if err != nil {
			return nil, err
		}
		out[i] = f
	}
	return out, nil
}

func validLat(f float64) bool { return f >= -90 && f <= 90 }
func validLon(f float64) bool { return f >= -180 && f <= 180 }

// parseTime accepts an RFC 3339 instant, a local datetime or a local date.
// With a city the latter two are read in its zone and returned as instants;
// without one they come back as a wall clock in UTC with local set.
func parseTime(s string, city *City) (t time.Time, local bool, err error) {
	if t, err := time.Parse(time.RFC3339, s); err == nil {
		return t, false, nil
	}
	loc := time.UTC
	if city != nil {
		loc = city.Loc()
	}
	for _, layout := range []string{"2006-01-02T15:04:05", "2006-01-02T15:04", "2006-01-02"} {
		if t, err := time.ParseInLocation(layout, s, loc); err == nil {
			return t, city == nil, nil
		}
	}
	return time.Time{}, false, fmt.Errorf("bad time")
}
