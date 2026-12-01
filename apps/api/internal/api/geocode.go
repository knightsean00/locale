package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	photonURL      = "https://photon.komoot.io/api/"
	userAgent      = "LocaleEventMap/0.1 (non-profit; contact via repo)"
	minGeocodeLen  = 3
	maxGeocodeLen  = 100
	geocodeResults = 5
)

type Place struct {
	Name  string  `json:"name"`
	Label string  `json:"label"`
	Lat   float64 `json:"lat"`
	Lon   float64 `json:"lon"`
}

var (
	errBusy     = errors.New("geocoder busy")
	errUpstream = errors.New("geocoder unavailable")
)

// Geocoder proxies Photon with a cache and a global upstream rate limit.
// Queries are never logged and errors never carry the request URL.
type Geocoder struct {
	baseURL  string
	client   *http.Client
	cache    *lru[[]Place]
	interval time.Duration
	maxWait  time.Duration

	mu   sync.Mutex
	next time.Time
}

func NewGeocoder(baseURL string) *Geocoder {
	if baseURL == "" {
		baseURL = photonURL
	}
	return &Geocoder{
		baseURL:  baseURL,
		client:   &http.Client{Timeout: 5 * time.Second},
		cache:    newLRU[[]Place](1000, time.Hour),
		interval: time.Second,
		maxWait:  2 * time.Second,
	}
}

// reserve claims the next upstream slot, or reports how long to wait. It
// fails when the queue is already longer than maxWait.
func (g *Geocoder) reserve(now time.Time) (time.Duration, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	slot := g.next
	if slot.Before(now) {
		slot = now
	}
	wait := slot.Sub(now)
	if wait > g.maxWait {
		return 0, errBusy
	}
	g.next = slot.Add(g.interval)
	return wait, nil
}

// roundBias rounds the viewport centre to about 11 km: enough to rank
// nearby places first, and it keeps the cache useful and the exact position
// away from the upstream.
func roundBias(p *LatLon) *LatLon {
	if p == nil {
		return nil
	}
	return &LatLon{math.Round(p.Lat*10) / 10, math.Round(p.Lon*10) / 10}
}

// parseBias reads the optional viewport centre.
func parseBias(latS, lonS string) (*LatLon, error) {
	if latS == "" && lonS == "" {
		return nil, nil
	}
	if latS == "" || lonS == "" {
		return nil, bad("lat and lon must be given together")
	}
	lat, err1 := strconv.ParseFloat(latS, 64)
	lon, err2 := strconv.ParseFloat(lonS, 64)
	if err1 != nil || err2 != nil || !validLat(lat) || !validLon(lon) {
		return nil, bad("lat/lon out of range")
	}
	return &LatLon{lat, lon}, nil
}

// Search looks a place up. With a city, results are biased to and limited to
// its bbox and bias is ignored; without one they are only biased to bias.
func (g *Geocoder) Search(ctx context.Context, q string, city *City, bias *LatLon) ([]Place, error) {
	q = strings.Join(strings.Fields(q), " ")
	if len([]rune(q)) < minGeocodeLen {
		return []Place{}, nil
	}
	if len([]rune(q)) > maxGeocodeLen {
		q = string([]rune(q)[:maxGeocodeLen])
	}
	bias = roundBias(bias)
	key := "|" + strings.ToLower(q)
	switch {
	case city != nil:
		key = city.Slug + key
	case bias != nil:
		key = fmt.Sprintf("@%.1f,%.1f", bias.Lat, bias.Lon) + key
	}
	if v, ok := g.cache.Get(key); ok {
		return v, nil
	}
	wait, err := g.reserve(time.Now())
	if err != nil {
		return nil, err
	}
	if wait > 0 {
		select {
		case <-time.After(wait):
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
	places, err := g.fetch(ctx, q, city, bias)
	if err != nil {
		return nil, errUpstream
	}
	g.cache.Put(key, places)
	return places, nil
}

func (g *Geocoder) fetch(ctx context.Context, q string, city *City, bias *LatLon) ([]Place, error) {
	v := url.Values{}
	v.Set("q", q)
	v.Set("limit", fmt.Sprint(geocodeResults))
	v.Set("lang", "en")
	if city != nil {
		v.Set("lat", fmt.Sprint(city.Lat))
		v.Set("lon", fmt.Sprint(city.Lon))
		v.Set("bbox", fmt.Sprintf("%f,%f,%f,%f", city.BBox[0], city.BBox[1], city.BBox[2], city.BBox[3]))
	} else if bias != nil {
		v.Set("lat", fmt.Sprint(bias.Lat))
		v.Set("lon", fmt.Sprint(bias.Lon))
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, g.baseURL+"?"+v.Encode(), nil)
	if err != nil {
		return nil, errUpstream
	}
	req.Header.Set("User-Agent", userAgent)
	req.Header.Set("Accept", "application/json")
	resp, err := g.client.Do(req)
	if err != nil {
		return nil, errUpstream
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, errUpstream
	}
	var body struct {
		Features []struct {
			Geometry struct {
				Coordinates []float64 `json:"coordinates"`
			} `json:"geometry"`
			Properties map[string]any `json:"properties"`
		} `json:"features"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(nil, resp.Body, 1<<20)).Decode(&body); err != nil {
		return nil, errUpstream
	}
	places := []Place{}
	for _, f := range body.Features {
		if len(f.Geometry.Coordinates) < 2 {
			continue
		}
		name := prop(f.Properties, "name")
		if name == "" {
			name = strings.TrimSpace(prop(f.Properties, "street") + " " + prop(f.Properties, "housenumber"))
		}
		if name == "" {
			continue
		}
		places = append(places, Place{
			Name: name, Label: placeLabel(name, f.Properties),
			Lon: f.Geometry.Coordinates[0], Lat: f.Geometry.Coordinates[1],
		})
		if len(places) == geocodeResults {
			break
		}
	}
	return places, nil
}

func prop(m map[string]any, k string) string {
	s, _ := m[k].(string)
	return strings.TrimSpace(s)
}

// placeLabel appends the first available locality, e.g. "King's Cross, London".
func placeLabel(name string, p map[string]any) string {
	for _, k := range []string{"city", "district", "locality", "county", "state"} {
		if v := prop(p, k); v != "" && v != name {
			return name + ", " + v
		}
	}
	return name
}
