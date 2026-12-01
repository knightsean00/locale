package api

import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"strconv"
	"time"
)

const maxDetailOccurrences = 50

type Server struct {
	store       Store
	geo         *Geocoder
	defaultCity string
	maxBBox     float64
	grace       time.Duration
	logf        func(format string, args ...any)
}

func NewServer(store Store, geo *Geocoder, defaultCity string) *Server {
	return &Server{store: store, geo: geo, defaultCity: defaultCity, maxBBox: DefaultMaxBBoxDeg2, grace: DefaultStartedGrace, logf: log.Printf}
}

// DefaultMaxBBoxDeg2 is the largest viewport (in square degrees) a cross-city
// /events query accepts. A 1920x1080 map at zoom 9 spans about 2.6 x 1.0
// degrees at London or New York latitudes (2.7 deg2), so a metro area fits
// with some margin; a country (the UK is over 80) does not.
const DefaultMaxBBoxDeg2 = 4.0

// SetMaxBBoxDeg2 sets the bbox area limit; 0 turns it off.
func (s *Server) SetMaxBBoxDeg2(v float64) { s.maxBBox = v }

// SetStartedGrace sets how long an occurrence with no end stays listed after it starts.
func (s *Server) SetStartedGrace(d time.Duration) { s.grace = d }

// ParseMaxBBoxDeg2 reads LOCALE_MAX_BBOX_DEG2; empty means the default.
func ParseMaxBBoxDeg2(s string) (float64, error) {
	if s == "" {
		return DefaultMaxBBoxDeg2, nil
	}
	v, err := strconv.ParseFloat(s, 64)
	if err != nil || v < 0 {
		return 0, errors.New("LOCALE_MAX_BBOX_DEG2 must be a non-negative number")
	}
	return v, nil
}

// Handler wires the routes. Request logging records method, path, status and
// duration only; query strings (lat, lon, q) are never written.
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", s.health)
	mux.HandleFunc("GET /api/v1/cities", s.cities)
	mux.HandleFunc("GET /api/v1/cities/{slug}", s.city)
	mux.HandleFunc("GET /api/v1/categories", s.categories)
	mux.HandleFunc("GET /api/v1/events", s.events)
	mux.HandleFunc("GET /api/v1/events/{id}", s.event)
	mux.HandleFunc("GET /api/v1/geocode", s.geocode)
	return s.logging(mux)
}

type statusWriter struct {
	http.ResponseWriter
	status int
}

func (w *statusWriter) WriteHeader(code int) {
	w.status = code
	w.ResponseWriter.WriteHeader(code)
}

func (s *Server) logging(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		sw := &statusWriter{ResponseWriter: w, status: http.StatusOK}
		next.ServeHTTP(sw, r)
		s.logf("%s %s %d %s", r.Method, r.URL.Path, sw.status, time.Since(start).Round(time.Millisecond))
	})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func writeError(w http.ResponseWriter, status int, msg string) {
	writeJSON(w, status, map[string]string{"error": msg})
}

func (s *Server) fail(w http.ResponseWriter, err error) {
	var bp badParam
	var tl bboxTooLarge
	switch {
	case errors.As(err, &tl):
		writeJSON(w, http.StatusBadRequest, map[string]any{
			"error": tl.Error(), "code": "bbox_too_large", "max_bbox_deg2": tl.MaxDeg2,
		})
	case errors.As(err, &bp):
		writeError(w, http.StatusBadRequest, bp.Error())
	case errors.Is(err, ErrNotFound):
		writeError(w, http.StatusNotFound, "not found")
	default:
		// err can embed SQL text; keep it out of the response.
		s.logf("internal error: %v", err)
		writeError(w, http.StatusInternalServerError, "internal error")
	}
}

func (s *Server) cityParam(ctx context.Context, slug string) (*City, error) {
	if slug == "" {
		slug = s.defaultCity
	}
	if !reSlug.MatchString(slug) {
		return nil, ErrNotFound
	}
	return s.store.City(ctx, slug)
}

func (s *Server) health(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
	defer cancel()
	if err := s.store.Ping(ctx); err != nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{"ok": false})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func cityJSON(c *City) map[string]any {
	return map[string]any{
		"slug": c.Slug, "name": c.Name, "tz": c.TZ,
		"center": map[string]float64{"lat": c.Lat, "lon": c.Lon},
		"bbox":   c.BBox,
	}
}

func (s *Server) city(w http.ResponseWriter, r *http.Request) {
	c, err := s.cityParam(r.Context(), r.PathValue("slug"))
	if err != nil {
		s.fail(w, err)
		return
	}
	writeJSON(w, http.StatusOK, cityJSON(c))
}

func (s *Server) cities(w http.ResponseWriter, r *http.Request) {
	cs, err := s.store.Cities(r.Context())
	if err != nil {
		s.fail(w, err)
		return
	}
	out := make([]map[string]any, 0, len(cs))
	for _, c := range cs {
		out = append(out, cityJSON(c))
	}
	writeJSON(w, http.StatusOK, map[string]any{"cities": out})
}

func (s *Server) categories(w http.ResponseWriter, r *http.Request) {
	cats, err := s.store.Categories(r.Context())
	if err != nil {
		s.fail(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"categories": cats})
}

func (s *Server) events(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	var city *City
	// A bbox, or a radius around lat/lon, without a city is a cross-city query.
	radius := q.Get("lat") != "" && q.Get("lon") != "" && q.Get("max_distance_m") != ""
	if q.Get("city") != "" || (q.Get("bbox") == "" && !radius) {
		var err error
		if city, err = s.cityParam(r.Context(), q.Get("city")); err != nil {
			if errors.Is(err, ErrNotFound) {
				err = bad("unknown city")
			}
			s.fail(w, err)
			return
		}
	}
	f, err := ParseFilter(q, city, time.Now(), s.maxBBox)
	if err != nil {
		s.fail(w, err)
		return
	}
	f.Grace = s.grace
	rows, more, err := s.store.Events(r.Context(), f)
	if err != nil {
		s.fail(w, err)
		return
	}
	items := make([]EventItem, 0, len(rows))
	for _, row := range rows {
		items = append(items, ToItem(row, false))
	}
	var next *string
	if more {
		c := encodeCursor(f.Offset + len(rows))
		next = &c
	}
	writeJSON(w, http.StatusOK, map[string]any{"events": items, "next_cursor": next, "count": len(items)})
}

func (s *Server) event(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		s.fail(w, bad("id must be a positive integer"))
		return
	}
	now := time.Now()
	f := Filter{
		EventID: id, From: now, To: now.AddDate(100, 0, 0),
		Sort: "soon", Limit: 1, IncludeOnline: true, Grace: s.grace,
	}
	rows, _, err := s.store.Events(r.Context(), f)
	if err != nil {
		s.fail(w, err)
		return
	}
	if len(rows) == 0 {
		s.fail(w, ErrNotFound)
		return
	}
	occs, err := s.store.Occurrences(r.Context(), rows[0].EventID, maxDetailOccurrences)
	if err != nil {
		s.fail(w, err)
		return
	}
	item := ToItem(rows[0], true)
	points := make([]Point, 0, len(occs))
	for _, o := range occs {
		points = append(points, occurrencePoint(o))
	}
	item.Occurrences = &points
	writeJSON(w, http.StatusOK, item)
}

func (s *Server) geocode(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	var city *City
	if slug := q.Get("city"); slug != "" {
		var err error
		if city, err = s.cityParam(r.Context(), slug); err != nil {
			if errors.Is(err, ErrNotFound) {
				err = bad("unknown city")
			}
			s.fail(w, err)
			return
		}
	}
	bias, err := parseBias(q.Get("lat"), q.Get("lon"))
	if err != nil {
		s.fail(w, err)
		return
	}
	places, err := s.geo.Search(r.Context(), q.Get("q"), city, bias)
	switch {
	case errors.Is(err, errBusy):
		w.Header().Set("Retry-After", "2")
		writeError(w, http.StatusTooManyRequests, "place search is busy, try again shortly")
	case errors.Is(err, errUpstream):
		writeError(w, http.StatusBadGateway, "place search is unavailable")
	case err != nil:
		s.fail(w, err)
	default:
		writeJSON(w, http.StatusOK, map[string]any{"places": places})
	}
}
