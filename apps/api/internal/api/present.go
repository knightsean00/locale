package api

import (
	"sync"
	"time"
)

const (
	listDescriptionRunes = 300
	maxUpcomingTimes     = 8
)

type Point struct {
	StartsAt string  `json:"starts_at"`
	EndsAt   *string `json:"ends_at"`
	// IANA zone of the occurrence; local_date and local_time are in it.
	TZ        string `json:"tz"`
	LocalDate string `json:"local_date"`
	LocalTime string `json:"local_time"`
	// "exact", "hour" or "day"; with "day" local_time is a placeholder, not a start time.
	TimePrecision string  `json:"time_precision"`
	Lat           float64 `json:"lat"`
	Lon           float64 `json:"lon"`
	// True when the occurrence has started and is still shown (stated end, or the start grace).
	InProgress bool `json:"in_progress"`
}

type Venue struct {
	ID      *int64  `json:"id"`
	Name    string  `json:"name"`
	Address *string `json:"address"`
}

type Price struct {
	State    string   `json:"state"`
	Min      *float64 `json:"min"`
	Max      *float64 `json:"max"`
	Currency string   `json:"currency"`
}

type Source struct {
	Name string `json:"name"`
	URL  string `json:"url"`
}

type EventItem struct {
	ID            int64    `json:"id"`
	Title         string   `json:"title"`
	Description   *string  `json:"description"`
	Status        string   `json:"status"`
	Next          Point    `json:"next"`
	UpcomingCount int      `json:"upcoming_count"`
	UpcomingTimes []string `json:"upcoming_times"`
	IsSeries      bool     `json:"is_series"`
	Venue         *Venue   `json:"venue"`
	DistanceM     *int     `json:"distance_m"`
	Price         Price    `json:"price"`
	Categories    []string `json:"categories"`
	Sources       []Source `json:"sources"`
	URL           *string  `json:"url"`
	MergedIDs     []int64  `json:"merged_ids,omitempty"`
	Occurrences   *[]Point `json:"occurrences,omitempty"`
}

var (
	locMu    sync.Mutex
	locCache = map[string]*time.Location{}
)

func loadLocation(name string) *time.Location {
	locMu.Lock()
	defer locMu.Unlock()
	if l, ok := locCache[name]; ok {
		return l
	}
	l, err := time.LoadLocation(name)
	if err != nil {
		l = time.UTC
	}
	locCache[name] = l
	return l
}

func fmtTime(t time.Time, tz string) string {
	return t.In(loadLocation(tz)).Format(time.RFC3339)
}

func fmtTimePtr(t *time.Time, tz string) *string {
	if t == nil {
		return nil
	}
	s := fmtTime(*t, tz)
	return &s
}

func occurrencePoint(o OccurrenceRow) Point {
	return Point{
		StartsAt: fmtTime(o.StartsAt, o.TZ), EndsAt: fmtTimePtr(o.EndsAt, o.TZ), TZ: o.TZ,
		LocalDate: o.LocalDate, LocalTime: o.LocalTime, TimePrecision: o.TimePrecision, Lat: o.Lat, Lon: o.Lon,
		InProgress: o.InProgress,
	}
}

// ToItem converts a database row into the public JSON shape. Descriptions
// are cleaned to plain text and link-backs are re-checked here so a bad URL
// can never leave the process. full keeps the whole description.
func ToItem(r EventRow, full bool) EventItem {
	it := EventItem{
		ID: r.EventID, Title: r.Title,
		Status: "scheduled",
		Next: Point{
			StartsAt: fmtTime(r.StartsAt, r.TZ), EndsAt: fmtTimePtr(r.EndsAt, r.TZ), TZ: r.TZ,
			LocalDate: r.LocalDate, LocalTime: r.LocalTime, TimePrecision: r.TimePrecision, Lat: r.Lat, Lon: r.Lon,
			InProgress: r.InProgress,
		},
		UpcomingCount: r.Count,
		UpcomingTimes: make([]string, 0, len(r.Times)),
		IsSeries:      r.Count > 1,
		Price:         Price{State: r.PriceState, Min: r.PriceMin, Max: r.PriceMax, Currency: r.Currency},
		Categories:    r.Categories,
		Sources:       []Source{},
	}
	if it.Categories == nil {
		it.Categories = []string{}
	}
	switch {
	case r.EventStatus == "cancelled" || r.AllCancelled:
		it.Status = "cancelled"
	case r.EventStatus == "postponed":
		it.Status = "postponed"
	}
	for i, t := range r.Times {
		if i > 0 && t.Equal(r.Times[i-1]) {
			continue
		}
		if len(it.UpcomingTimes) == maxUpcomingTimes {
			break
		}
		it.UpcomingTimes = append(it.UpcomingTimes, fmtTime(t, r.TZ))
	}
	switch {
	case r.VenueID != nil && r.VenueName != nil:
		it.Venue = &Venue{ID: r.VenueID, Name: *r.VenueName, Address: r.VenueAddress}
	case r.SrcVenueName != nil:
		// no matched venue row: use the place the source itself named
		it.Venue = &Venue{Name: *r.SrcVenueName, Address: r.SrcVenueAddr}
	}
	if r.Dist != nil {
		d := int(*r.Dist + 0.5)
		it.DistanceM = &d
	}
	if r.Description != nil {
		d := PlainText(*r.Description)
		if !full {
			d = Truncate(d, listDescriptionRunes)
		}
		if d != "" {
			it.Description = &d
		}
	}
	if r.URL != nil {
		if u := PublicURL(*r.URL); u != "" {
			it.URL = &u
		}
	}
	seen := map[Source]bool{}
	for _, s := range parseSources(r.Sources) {
		src := Source{Name: s.Name, URL: PublicURL(s.URL)}
		if src.URL != "" && !seen[src] {
			seen[src] = true
			it.Sources = append(it.Sources, src)
		}
	}
	it.MergedIDs = r.MergedIDs
	return it
}
