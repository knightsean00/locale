package api

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"net/url"
	"sync/atomic"
	"testing"
	"time"
)

const photonBody = `{"features":[
 {"geometry":{"coordinates":[-0.1239,51.5308]},"properties":{"name":"King's Cross","city":"London"}},
 {"geometry":{"coordinates":[-0.12,51.53]},"properties":{"street":"Pancras Road","housenumber":"1","district":"Camden"}},
 {"geometry":{"coordinates":[]},"properties":{"name":"broken"}}]}`

func photonStub(t *testing.T, hits *atomic.Int32, ua *atomic.Value) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		ua.Store(r.Header.Get("User-Agent"))
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(photonBody))
	}))
	t.Cleanup(srv.Close)
	return srv
}

func TestGeocoderSearch(t *testing.T) {
	var hits atomic.Int32
	var ua atomic.Value
	g := NewGeocoder(photonStub(t, &hits, &ua).URL)
	g.interval = time.Millisecond

	places, err := g.Search(context.Background(), "  Kings  Cross ", testCity, nil)
	if err != nil {
		t.Fatal(err)
	}
	if len(places) != 2 || places[0].Label != "King's Cross, London" || places[0].Lat != 51.5308 || places[0].Lon != -0.1239 {
		t.Errorf("places = %+v", places)
	}
	if places[1].Name != "Pancras Road 1" || places[1].Label != "Pancras Road 1, Camden" {
		t.Errorf("fallback name/label: %+v", places[1])
	}
	if ua.Load() != "LocaleEventMap/0.1 (non-profit; contact via repo)" {
		t.Errorf("user agent = %v", ua.Load())
	}

	if _, err := g.Search(context.Background(), "kings cross", testCity, nil); err != nil || hits.Load() != 1 {
		t.Errorf("repeat query should hit the cache: hits=%d err=%v", hits.Load(), err)
	}
	if p, _ := g.Search(context.Background(), "ab", testCity, nil); len(p) != 0 || hits.Load() != 1 {
		t.Error("short queries must return empty without an upstream call")
	}
}

func TestGeocoderRateLimit(t *testing.T) {
	var hits atomic.Int32
	var ua atomic.Value
	g := NewGeocoder(photonStub(t, &hits, &ua).URL)
	g.interval = time.Hour
	g.maxWait = time.Second

	if _, err := g.Search(context.Background(), "first query", testCity, nil); err != nil {
		t.Fatal(err)
	}
	if _, err := g.Search(context.Background(), "second query", testCity, nil); !errors.Is(err, errBusy) {
		t.Errorf("want errBusy, got %v", err)
	}
	if hits.Load() != 1 {
		t.Errorf("upstream hits = %d", hits.Load())
	}
}

func TestGeocoderUpstreamErrorHidesQuery(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Error(w, "boom", http.StatusInternalServerError)
	}))
	defer srv.Close()
	g := NewGeocoder(srv.URL)
	_, err := g.Search(context.Background(), "secret place", testCity, nil)
	if !errors.Is(err, errUpstream) {
		t.Fatalf("got %v", err)
	}
}

func TestGeocoderWithoutCity(t *testing.T) {
	var got atomic.Value
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got.Store(r.URL.Query())
		_, _ = w.Write([]byte(photonBody))
	}))
	defer srv.Close()
	g := NewGeocoder(srv.URL)
	g.interval = time.Millisecond

	if _, err := g.Search(context.Background(), "kings cross", nil, &LatLon{51.5321, -0.1233}); err != nil {
		t.Fatal(err)
	}
	q := got.Load().(url.Values)
	if q.Get("bbox") != "" || q.Get("lat") != "51.5" || q.Get("lon") != "-0.1" {
		t.Errorf("want rounded bias and no bbox, got %v", q)
	}
	if _, err := g.Search(context.Background(), "kings cross", nil, nil); err != nil {
		t.Fatal(err)
	}
	if q = got.Load().(url.Values); q.Get("lat") != "" || q.Get("bbox") != "" {
		t.Errorf("no city and no bias must send neither: %v", q)
	}
	if _, err := g.Search(context.Background(), "kings cross", testCity, &LatLon{1, 1}); err != nil {
		t.Fatal(err)
	}
	if q = got.Load().(url.Values); q.Get("bbox") == "" || q.Get("lat") != "0" && q.Get("lat") == "1" {
		t.Errorf("with a city the bias is ignored: %v", q)
	}
}
