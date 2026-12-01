package api

import (
	"context"
	"encoding/json"
	"net/url"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
)

const defaultTestDB = "postgres://locale:locale@localhost:5432/locale?sslmode=disable"

// dbTx opens a transaction on the local database and rolls it back when the
// test ends; the test is skipped when Postgres is unreachable or unmigrated.
func dbTx(t *testing.T) (pgx.Tx, context.Context) {
	t.Helper()
	dsn := os.Getenv("DATABASE_URL")
	if dsn == "" {
		dsn = defaultTestDB
	}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	t.Cleanup(cancel)
	conn, err := pgx.Connect(ctx, dsn)
	if err != nil {
		t.Skipf("postgres unreachable: %v", err)
	}
	t.Cleanup(func() { conn.Close(context.Background()) })
	var ok bool
	if err := conn.QueryRow(ctx, "SELECT to_regclass('read_occurrence') IS NOT NULL").Scan(&ok); err != nil || !ok {
		t.Skip("read model not migrated (run goose up)")
	}
	tx, err := conn.Begin(ctx)
	if err != nil {
		t.Skipf("cannot begin: %v", err)
	}
	t.Cleanup(func() { tx.Rollback(context.Background()) })
	return tx, ctx
}

type fixture struct {
	dice, ticketmaster, timetable, unmatched, series, delisted, past, noGeog, online int64
}

// seed builds a small city far from any real data, so assertions are exact.
func seed(t *testing.T, tx pgx.Tx, ctx context.Context) fixture {
	t.Helper()
	exec := func(sql string, args ...any) {
		t.Helper()
		if _, err := tx.Exec(ctx, sql, args...); err != nil {
			t.Fatalf("%v\n%s", err, sql)
		}
	}
	id := func(sql string, args ...any) int64 {
		t.Helper()
		var n int64
		if err := tx.QueryRow(ctx, sql, args...).Scan(&n); err != nil {
			t.Fatalf("%v\n%s", err, sql)
		}
		return n
	}
	exec(`INSERT INTO city (slug, name, country, tz, currency, boundary, centroid) VALUES
	  ('testville', 'Testville', 'DE', 'Europe/Berlin', 'EUR',
	   ST_Multi(ST_MakeEnvelope(10, 50, 11, 51, 4326))::geography, ST_SetSRID(ST_MakePoint(10.5, 50.5), 4326)::geography)`)
	exec(`INSERT INTO tag (slug, label, kind) VALUES ('music', 'Music', 'category'), ('comedy', 'Comedy', 'category'), ('networking', 'Networking and business', 'category')
	  ON CONFLICT DO NOTHING`)

	src := func(slug string) int64 {
		return id(`INSERT INTO source (slug, name, method) VALUES ($1, $2, 'api') RETURNING id`, "zz-"+slug, "Src "+slug)
	}
	dice, tm, tt := src("dice"), src("tm"), src("tt")
	exec(`UPDATE source SET display_name = 'Dice' WHERE id = $1`, dice)

	venueA := id(`INSERT INTO venue (name, address, postcode, city, country, tz, geog) VALUES
	  ('Hall A', '1 Main St', 'T1 1AA', 'Testville', 'DE', 'Europe/Berlin', ST_SetSRID(ST_MakePoint(10.50, 50.50), 4326)::geography) RETURNING id`)
	venueB := id(`INSERT INTO venue (name, city, country, tz, geog) VALUES
	  ('Far Barn', 'Testville', 'DE', 'Europe/Berlin', ST_SetSRID(ST_MakePoint(10.90, 50.90), 4326)::geography) RETURNING id`)

	event := func(title, price string, attendance string) int64 {
		return id(`INSERT INTO event (title, price_state, attendance_mode, online_url)
		  VALUES ($1, $2::price_state, $3::attendance_mode, CASE WHEN $3 = 'online' THEN 'https://x.example/live' END) RETURNING id`,
			title, price, attendance)
	}
	// local wall-clock time tomorrow, converted to an instant in the city zone
	occ := func(ev, venue int64, dayOffset int, hhmm string, lon, lat float64) {
		exec(`INSERT INTO event_occurrence (event_id, venue_id, geog, starts_at_utc, starts_local, tz)
		  SELECT $1, NULLIF($2, 0), ST_SetSRID(ST_MakePoint($5, $6), 4326)::geography,
		         t AT TIME ZONE 'Europe/Berlin', t, 'Europe/Berlin'
		  FROM (SELECT ((now() AT TIME ZONE 'Europe/Berlin')::date + $3::int + $4::time)::timestamp AS t) x`,
			ev, venue, dayOffset, hhmm, lon, lat)
	}
	link := func(ev, source int64, key string, primary bool, status string, payload, raw string) {
		se := id(`INSERT INTO source_event (source_id, observation_key, payload, raw_payload, extraction_method, status)
		  VALUES ($1, $2, $3::jsonb, NULLIF($4, '')::jsonb, 'api', $5::observation_status) RETURNING id`,
			source, key, payload, raw, status)
		exec(`INSERT INTO event_source_link (event_id, source_event_id, is_primary, match_method) VALUES ($1, $2, $3, 'exact_id')`,
			ev, se, primary)
	}

	var f fixture
	f.dice = event("Dice Gig", "free", "offline")
	occ(f.dice, venueA, 1, "19:30", 10.50, 50.50)
	exec(`INSERT INTO event_tag (event_id, tag_id, source) SELECT $1, id, 'rule' FROM tag WHERE slug = 'music'`, f.dice)
	link(f.dice, dice, "d1", true, "active",
		`{"description":"**Doors 7pm** 🎉 <b>free</b> entry"}`,
		`{"url":"https://dice.fm/event/abc-dice-gig"}`)

	f.ticketmaster = event("Arena Show", "known", "offline")
	exec(`INSERT INTO event_tag (event_id, tag_id, source) SELECT $1, id, 'rule' FROM tag WHERE slug = 'networking'`, f.ticketmaster)
	exec(`UPDATE event SET price_min = 35.31, price_max = 60 WHERE id = $1`, f.ticketmaster)
	occ(f.ticketmaster, venueB, 2, "21:00", 10.90, 50.90)
	link(f.ticketmaster, tm, "t1", true, "active",
		`{"ticket_url":"https://www.ticketmaster.co.uk/arena-show/event/1AB"}`,
		`{"url":"https://app.ticketmaster.com/discovery/v2/events/1AB.json?apikey=SECRET"}`)

	f.timetable = event("Flow Yoga", "unknown", "offline")
	occ(f.timetable, 0, 1, "12:00", 10.30, 50.30)
	link(f.timetable, tt, "y1", true, "active", `{"ticket_url":null}`,
		`{"document_url":"file:var/cache/bench/documents/yoga.pdf"}`)

	f.series = event("Lane Swim", "known", "offline")
	for i := 0; i < 12; i++ {
		occ(f.series, venueA, 1, []string{"09:00", "09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00", "13:30", "14:00", "14:30"}[i], 10.50, 50.50)
	}
	link(f.series, dice, "s1", true, "active", `{}`, `{"url":"https://example.org/better/swim"}`)

	f.delisted = event("Gone Gig", "unknown", "offline")
	occ(f.delisted, venueA, 1, "20:00", 10.50, 50.50)
	link(f.delisted, dice, "g1", true, "delisted", `{}`, `{"url":"https://dice.fm/event/gone"}`)

	f.unmatched = event("Comedy Freaks", "unknown", "offline")
	occ(f.unmatched, 0, 1, "20:30", 10.55, 50.55)
	link(f.unmatched, dice, "u1", true, "active",
		`{"venue_name":"The Basement Bar","address":"9 Side St"}`, `{"url":"https://dice.fm/event/freaks"}`)

	f.past = event("Old Gig", "unknown", "offline")
	occ(f.past, venueA, -2, "20:00", 10.50, 50.50)
	link(f.past, dice, "p1", true, "active", `{}`, `{"url":"https://dice.fm/event/old"}`)

	f.noGeog = event("Nowhere Gig", "unknown", "offline")
	exec(`INSERT INTO event_occurrence (event_id, starts_at_utc, starts_local, tz)
	  VALUES ($1, now() + interval '1 day', (now() + interval '1 day') AT TIME ZONE 'Europe/Berlin', 'Europe/Berlin')`, f.noGeog)
	link(f.noGeog, dice, "n1", true, "active", `{}`, `{"url":"https://dice.fm/event/nowhere"}`)

	f.online = event("Webinar", "unknown", "online")
	occ(f.online, 0, 1, "18:00", 10.50, 50.50)
	link(f.online, dice, "o1", true, "active", `{}`, `{"url":"https://dice.fm/event/web"}`)

	exec(`REFRESH MATERIALIZED VIEW read_event_link`)
	return f
}

func listEvents(t *testing.T, st *PgStore, ctx context.Context, qs string) []EventItem {
	t.Helper()
	city, err := st.City(ctx, "testville")
	if err != nil {
		t.Fatal(err)
	}
	v, _ := url.ParseQuery(qs)
	f, err := ParseFilter(v, city, time.Now(), 0)
	if err != nil {
		t.Fatalf("%q: %v", qs, err)
	}
	rows, _, err := st.Events(ctx, f)
	if err != nil {
		t.Fatalf("%q: %v", qs, err)
	}
	items := make([]EventItem, 0, len(rows))
	for _, r := range rows {
		items = append(items, ToItem(r, false))
	}
	return items
}

func titles(items []EventItem) string {
	var s []string
	for _, i := range items {
		s = append(s, i.Title)
	}
	return strings.Join(s, "|")
}

func TestStoreEvents(t *testing.T) {
	tx, ctx := dbTx(t)
	f := seed(t, tx, ctx)
	st := NewStore(tx, nil)

	all := listEvents(t, st, ctx, "")
	if got := titles(all); got != "Lane Swim|Flow Yoga|Dice Gig|Comedy Freaks|Arena Show" {
		t.Fatalf("default list = %s", got)
	}

	byTitle := map[string]EventItem{}
	for _, it := range all {
		byTitle[it.Title] = it
	}
	series := byTitle["Lane Swim"]
	if series.ID != f.series || series.UpcomingCount != 12 || !series.IsSeries || len(series.UpcomingTimes) != 8 || series.Next.LocalTime != "09:00" {
		t.Errorf("series card: %+v", series)
	}

	dice := byTitle["Dice Gig"]
	if dice.URL == nil || *dice.URL != "https://dice.fm/event/abc-dice-gig" {
		t.Errorf("dice url: %v", dice.URL)
	}
	if dice.Description == nil || *dice.Description != "Doors 7pm free entry" {
		t.Errorf("dice description: %v", dice.Description)
	}
	if dice.Venue == nil || dice.Venue.Name != "Hall A" || *dice.Venue.Address != "1 Main St, T1 1AA" {
		t.Errorf("dice venue: %+v", dice.Venue)
	}
	if len(dice.Sources) != 1 || dice.Sources[0].Name != "Dice" {
		t.Errorf("display_name must be used for the source name: %+v", dice.Sources)
	}
	if tm := byTitle["Arena Show"]; len(tm.Sources) != 1 || tm.Sources[0].Name != "Src tm" {
		t.Errorf("a source with no display_name falls back to its name: %+v", tm.Sources)
	}
	if len(dice.Categories) != 1 || dice.Categories[0] != "music" || dice.Price.State != "free" {
		t.Errorf("dice categories/price: %+v", dice)
	}
	if !strings.HasSuffix(dice.Next.StartsAt, "+01:00") && !strings.HasSuffix(dice.Next.StartsAt, "+02:00") || dice.Next.LocalTime != "19:30" || dice.Next.TimePrecision != "exact" {
		t.Errorf("dice time: %+v", dice.Next)
	}

	tm := byTitle["Arena Show"]
	if tm.URL == nil || *tm.URL != "https://www.ticketmaster.co.uk/arena-show/event/1AB" {
		t.Errorf("ticketmaster url should fall back to the public page: %v", tm.URL)
	}
	if tm.Price.Min == nil || *tm.Price.Min != 35.31 {
		t.Errorf("price: %+v", tm.Price)
	}

	if yoga := byTitle["Flow Yoga"]; yoga.URL != nil || len(yoga.Sources) != 0 || yoga.Venue != nil {
		t.Errorf("timetable must have no link-back: %+v", yoga)
	}

	body, _ := json.Marshal(all)
	if s := strings.ToLower(string(body)); strings.Contains(s, "apikey") || strings.Contains(s, "file:") {
		t.Errorf("response leaks key or file path: %s", s)
	}
}

func TestStoreFilters(t *testing.T) {
	tx, ctx := dbTx(t)
	seed(t, tx, ctx)
	st := NewStore(tx, nil)

	cases := []struct{ qs, want string }{
		{"tod_from=09:00&tod_to=10:00", "Lane Swim"},
		{"tod_from=19:00&tod_to=20:00", "Dice Gig"},
		{"tod_from=20:00&tod_to=24:00", "Comedy Freaks|Arena Show"},
		{"free=true", "Dice Gig"},
		{"cats=music", "Dice Gig"},
		{"cats=comedy", ""},
		{"exclude_cats=networking", "Lane Swim|Flow Yoga|Dice Gig|Comedy Freaks"},
		{"exclude_cats=music,networking", "Lane Swim|Flow Yoga|Comedy Freaks"},
		{"exclude_cats=comedy", "Lane Swim|Flow Yoga|Dice Gig|Comedy Freaks|Arena Show"},
		{"cats=music&exclude_cats=networking", "Dice Gig"},
		{"cats=music&exclude_cats=music", ""},
		{"q=hall", "Lane Swim|Dice Gig"},
		{"q=ARENA", "Arena Show"},
		{"q=%25", ""},
		{"bbox=10.8,50.8,11,51", "Arena Show"},
		{"include_online=true&tod_from=18:00&tod_to=18:00", "Webinar"},
		{"sort=az", "Arena Show|Comedy Freaks|Dice Gig|Flow Yoga|Lane Swim"},
		{"sort=price_asc", "Dice Gig|Arena Show|Lane Swim|Flow Yoga|Comedy Freaks"},
		{"lat=50.5&lon=10.5&max_distance_m=5000", "Lane Swim|Dice Gig"},
		{"lat=50.9&lon=10.9&sort=near", "Arena Show|Comedy Freaks|Lane Swim|Dice Gig|Flow Yoga"},
		{"limit=2", "Lane Swim|Flow Yoga"},
		{"to=" + time.Now().Add(time.Hour).UTC().Format(time.RFC3339), ""},
	}
	for _, c := range cases {
		if got := titles(listEvents(t, st, ctx, c.qs)); got != c.want {
			t.Errorf("%s: got %q want %q", c.qs, got, c.want)
		}
	}

	near := listEvents(t, st, ctx, "lat=50.5&lon=10.5&max_distance_m=5000")
	if near[0].DistanceM == nil || *near[0].DistanceM != 0 {
		t.Errorf("distance: %+v", near[0].DistanceM)
	}
	sw := listEvents(t, st, ctx, "tod_from=09:30&tod_to=10:30")
	if sw[0].UpcomingCount != 3 || sw[0].Next.LocalTime != "09:30" {
		t.Errorf("series next/count must follow the filter: %+v", sw[0])
	}
}

func TestStoreCityPagesAndDetail(t *testing.T) {
	tx, ctx := dbTx(t)
	f := seed(t, tx, ctx)
	st := NewStore(tx, nil)

	c, err := st.City(ctx, "testville")
	if err != nil || c.TZ != "Europe/Berlin" || c.BBox != [4]float64{10, 50, 11, 51} || c.Lat != 50.5 || c.Lon != 10.5 {
		t.Errorf("city: %+v %v", c, err)
	}
	if _, err := st.City(ctx, "nope"); err != ErrNotFound {
		t.Errorf("unknown city: %v", err)
	}
	cats, err := st.Categories(ctx)
	if err != nil {
		t.Fatal(err)
	}
	hasNetworking := false
	for _, c := range cats {
		hasNetworking = hasNetworking || c.Slug == "networking"
		if c.Slug == "ticketed" || c.Slug == "free" {
			t.Errorf("meta tag %q listed as a category", c.Slug)
		}
	}
	if !hasNetworking {
		t.Error("networking missing from categories")
	}

	rows, _, err := st.Events(ctx, Filter{EventID: f.series, From: time.Now(), To: time.Now().AddDate(1, 0, 0), Sort: "soon", Limit: 1, IncludeOnline: true})
	if err != nil || len(rows) != 1 {
		t.Fatalf("detail row: %v %d", err, len(rows))
	}
	occs, err := st.Occurrences(ctx, f.series, 50)
	if err != nil || len(occs) != 12 {
		t.Errorf("occurrences: %v %d", err, len(occs))
	} else if occs[0].TimePrecision != "exact" {
		t.Errorf("occurrence time_precision: %q", occs[0].TimePrecision)
	}
	for _, id := range []int64{f.delisted, f.past, f.noGeog} {
		rows, _, _ := st.Events(ctx, Filter{EventID: id, From: time.Now(), To: time.Now().AddDate(1, 0, 0), Sort: "soon", Limit: 1, IncludeOnline: true})
		if len(rows) != 0 {
			t.Errorf("event %d should not be visible", id)
		}
	}
}

func TestStoreVenueFallsBackToSourceVenue(t *testing.T) {
	tx, ctx := dbTx(t)
	seed(t, tx, ctx)
	st := NewStore(tx, nil)
	got := listEvents(t, st, ctx, "q=freaks")
	if len(got) != 1 {
		t.Fatalf("got %s", titles(got))
	}
	v := got[0].Venue
	if v == nil || v.ID != nil || v.Name != "The Basement Bar" || v.Address == nil || *v.Address != "9 Side St" {
		t.Errorf("venue = %+v", v)
	}
	if hall := listEvents(t, st, ctx, "q=dice")[0].Venue; hall == nil || hall.ID == nil {
		t.Errorf("matched venue must keep its id: %+v", hall)
	}
}

// seedSecondCity adds a city and an event in another zone, outside testville,
// that starts at 09:00 local on the same calendar date as Lane Swim.
func seedSecondCity(t *testing.T, tx pgx.Tx, ctx context.Context) {
	t.Helper()
	for _, sql := range []string{
		`INSERT INTO city (slug, name, country, tz, currency, boundary, centroid) VALUES
		  ('zonetown', 'Zonetown', 'JP', 'Asia/Tokyo', 'JPY',
		   ST_Multi(ST_MakeEnvelope(11.5, 51.5, 12.5, 52.5, 4326))::geography, ST_SetSRID(ST_MakePoint(12, 52), 4326)::geography)`,
		`WITH e AS (INSERT INTO event (title, price_state, attendance_mode) VALUES ('Tokyo Run', 'free', 'offline') RETURNING id)
		 INSERT INTO event_occurrence (event_id, geog, starts_at_utc, starts_local, tz)
		 SELECT e.id, ST_SetSRID(ST_MakePoint(12, 52), 4326)::geography, t AT TIME ZONE 'Asia/Tokyo', t, 'Asia/Tokyo'
		 FROM e, (SELECT ((now() AT TIME ZONE 'Europe/Berlin')::date + 1 + '09:00'::time)::timestamp AS t) x`,
	} {
		if _, err := tx.Exec(ctx, sql); err != nil {
			t.Fatalf("%v\n%s", err, sql)
		}
	}
}

func TestStoreBBoxAcrossCities(t *testing.T) {
	tx, ctx := dbTx(t)
	seed(t, tx, ctx)
	seedSecondCity(t, tx, ctx)
	st := NewStore(tx, nil)

	list := func(qs string, city string) []EventItem {
		t.Helper()
		var c *City
		if city != "" {
			var err error
			if c, err = st.City(ctx, city); err != nil {
				t.Fatal(err)
			}
		}
		v, _ := url.ParseQuery(qs)
		f, err := ParseFilter(v, c, time.Now(), 0)
		if err != nil {
			t.Fatalf("%q: %v", qs, err)
		}
		rows, _, err := st.Events(ctx, f)
		if err != nil {
			t.Fatalf("%q: %v", qs, err)
		}
		items := []EventItem{}
		for _, r := range rows {
			items = append(items, ToItem(r, false))
		}
		return items
	}
	box := "bbox=9.5,49.5,12.5,52.5"
	tomorrow := time.Now().In(loadLocation("Europe/Berlin")).AddDate(0, 0, 1).Format("2006-01-02")

	all := list(box, "")
	if got := titles(all); got != "Tokyo Run|Lane Swim|Flow Yoga|Dice Gig|Comedy Freaks|Arena Show" {
		t.Fatalf("both cities: %s", got)
	}
	if all[0].Next.TZ != "Asia/Tokyo" || all[0].Next.LocalTime != "09:00" || all[1].Next.TZ != "Europe/Berlin" {
		t.Errorf("tz on points: %+v / %+v", all[0].Next, all[1].Next)
	}
	if got := titles(list(box, "testville")); strings.Contains(got, "Tokyo") {
		t.Errorf("a city restricts to its own boundary: %s", got)
	}
	if got := titles(list("bbox=11.5,51.5,12.5,52.5", "")); got != "Tokyo Run" {
		t.Errorf("small box: %s", got)
	}

	// days and time of day are the occurrence's own local ones
	cases := []struct{ qs, want string }{
		{box + "&days=" + tomorrow + "&tod_from=08:30&tod_to=09:30", "Tokyo Run|Lane Swim"},
		{box + "&days=1999-01-01", ""},
		{box + "&tod_from=20:00&tod_to=24:00", "Comedy Freaks|Arena Show"},
		{box + "&from=" + tomorrow + "T09:00&to=" + tomorrow + "T09:30", "Tokyo Run|Lane Swim"},
		{box + "&from=" + tomorrow + "T09:01&to=" + tomorrow + "T10:00", "Tokyo Run|Lane Swim"}, // Tokyo Run (09:00, no end) is still on within its grace
		{box + "&from=" + tomorrow + "&to=" + tomorrow + "T09:00", ""},
		// an RFC 3339 instant is an instant: 09:00 Tokyo is 00:00 UTC
		{box + "&from=" + tomorrow + "T00:00:00Z&to=" + tomorrow + "T00:30:00Z", "Tokyo Run"},
	}
	for _, c := range cases {
		if got := titles(list(c.qs, "")); got != c.want {
			t.Errorf("%s: got %q want %q", c.qs, got, c.want)
		}
	}
	// with a city the zone is the city's
	if got := titles(list("days="+tomorrow+"&tod_from=08:30&tod_to=09:30", "testville")); got != "Lane Swim" {
		t.Errorf("city query: %s", got)
	}
}

func TestStoreCities(t *testing.T) {
	tx, ctx := dbTx(t)
	seed(t, tx, ctx)
	seedSecondCity(t, tx, ctx)
	cs, err := NewStore(tx, nil).Cities(ctx)
	if err != nil {
		t.Fatal(err)
	}
	by := map[string]*City{}
	for _, c := range cs {
		by[c.Slug] = c
	}
	z, tv := by["zonetown"], by["testville"]
	if z == nil || tv == nil || z.TZ != "Asia/Tokyo" || z.Lat != 52 || z.Lon != 12 || z.BBox != [4]float64{11.5, 51.5, 12.5, 52.5} || tv.Name != "Testville" {
		t.Errorf("cities: %+v %+v", z, tv)
	}
}

// TestStoreInProgress covers the visibility rule: a stated end wins, else
// start plus the grace.
func TestStoreInProgress(t *testing.T) {
	tx, ctx := dbTx(t)
	seed(t, tx, ctx)
	st := NewStore(tx, nil)

	add := func(title, starts, ends string) {
		t.Helper()
		var id int64
		if err := tx.QueryRow(ctx, `INSERT INTO event (title, price_state, attendance_mode) VALUES ($1, 'unknown', 'offline') RETURNING id`, title).Scan(&id); err != nil {
			t.Fatal(err)
		}
		if _, err := tx.Exec(ctx, `INSERT INTO event_occurrence (event_id, geog, starts_at_utc, ends_at_utc, starts_local, tz)
		  SELECT $1, ST_SetSRID(ST_MakePoint(10.60, 50.60), 4326)::geography, s, NULLIF($3, '')::timestamptz + interval '0',
		         s AT TIME ZONE 'Europe/Berlin', 'Europe/Berlin'
		  FROM (SELECT now() + $2::interval AS s) x`, id, starts, ends); err != nil {
			t.Fatal(err)
		}
	}
	add("Long Run", "-30 days", "")
	if _, err := tx.Exec(ctx, `UPDATE event_occurrence SET ends_at_utc = now() + interval '30 days'
	  WHERE event_id = (SELECT id FROM event WHERE title = 'Long Run')`); err != nil {
		t.Fatal(err)
	}
	add("Just Started", "-20 minutes", "")
	add("Started Earlier", "-40 minutes", "")
	add("Ended Yesterday", "-3 days", "")
	if _, err := tx.Exec(ctx, `UPDATE event_occurrence SET ends_at_utc = now() - interval '1 day'
	  WHERE event_id = (SELECT id FROM event WHERE title = 'Ended Yesterday')`); err != nil {
		t.Fatal(err)
	}

	got := listEvents(t, st, ctx, "q=")
	in := map[string]bool{}
	for _, it := range got {
		in[it.Title] = it.Next.InProgress
	}
	for title, want := range map[string]bool{"Long Run": true, "Just Started": true} {
		if inProgress, ok := in[title]; !ok || inProgress != want {
			t.Errorf("%s: listed=%v in_progress=%v", title, ok, inProgress)
		}
	}
	for _, title := range []string{"Started Earlier", "Ended Yesterday"} {
		if _, ok := in[title]; ok {
			t.Errorf("%s should not be listed", title)
		}
	}
	if _, ok := in["Dice Gig"]; !ok || in["Dice Gig"] {
		t.Errorf("future event: listed=%v in_progress=%v", ok, in["Dice Gig"])
	}

	// A window that starts after the run ends still excludes it.
	later := time.Now().AddDate(0, 0, 40).Format("2006-01-02")
	for _, it := range listEvents(t, st, ctx, "from="+later+"&to="+later) {
		if it.Title == "Long Run" {
			t.Error("run ended before the window but was listed")
		}
	}
	// A local-date window inside the run overlaps it.
	mid := time.Now().AddDate(0, 0, 10).Format("2006-01-02")
	found := false
	for _, it := range listEvents(t, st, ctx, "from="+mid+"&to="+mid) {
		found = found || it.Title == "Long Run"
	}
	if !found {
		t.Error("run spanning the window was not listed")
	}

	// A larger grace keeps the 40-minute-old point event.
	st.SetStartedGrace(time.Hour)
	city, _ := st.City(ctx, "testville")
	f, _ := ParseFilter(url.Values{}, city, time.Now(), 0)
	f.Grace = time.Hour
	rows, _, err := st.Events(ctx, f)
	if err != nil {
		t.Fatal(err)
	}
	seen := false
	for _, r := range rows {
		seen = seen || r.Title == "Started Earlier"
	}
	if !seen {
		t.Error("grace override not applied")
	}
}

// TestStoreSoonOrderLongRuns checks that started long runs sort after
// everything else under soon, and that paging across the boundary is stable.
func TestStoreSoonOrderLongRuns(t *testing.T) {
	tx, ctx := dbTx(t)
	seed(t, tx, ctx)
	st := NewStore(tx, nil)

	add := func(title, starts, ends string) {
		t.Helper()
		var id int64
		if err := tx.QueryRow(ctx, `INSERT INTO event (title, price_state, attendance_mode) VALUES ($1, 'unknown', 'offline') RETURNING id`, title).Scan(&id); err != nil {
			t.Fatal(err)
		}
		if _, err := tx.Exec(ctx, `INSERT INTO event_occurrence (event_id, geog, starts_at_utc, ends_at_utc, starts_local, tz)
		  SELECT $1, ST_SetSRID(ST_MakePoint(10.60, 50.60), 4326)::geography, s, CASE WHEN $3 = '' THEN NULL ELSE now() + $3::interval END,
		         s AT TIME ZONE 'Europe/Berlin', 'Europe/Berlin'
		  FROM (SELECT now() + $2::interval AS s) x`, id, starts, ends); err != nil {
			t.Fatal(err)
		}
	}
	add("Run A", "-60 days", "200 days")
	add("Run B", "-30 days", "20 days")
	add("Run C", "-2 days", "100 days")
	add("Soon 1", "3 days", "")
	add("Soon 2", "5 days", "")
	add("Soon 3", "9 days", "")
	add("Mid Short", "-10 minutes", "")
	add("Day Show", "-1 hour", "5 hours")

	const want = "Day Show|Mid Short|Soon 1|Soon 2|Soon 3|Run B|Run C|Run A"
	all := listEvents(t, st, ctx, "q=")
	var got []string
	for _, it := range all {
		for _, w := range strings.Split(want, "|") {
			if it.Title == w {
				got = append(got, w)
			}
		}
	}
	if g := strings.Join(got, "|"); g != want {
		t.Errorf("order = %s, want %s", g, want)
	}

	// Page through two at a time: no duplicates, same order as one big page.
	var paged []string
	seen := map[string]bool{}
	city, _ := st.City(ctx, "testville")
	for off := 0; off < len(all); off += 2 {
		f, _ := ParseFilter(url.Values{"limit": {"2"}}, city, time.Now(), 0)
		f.Offset = off
		rows, _, err := st.Events(ctx, f)
		if err != nil {
			t.Fatal(err)
		}
		for _, r := range rows {
			if seen[r.Title] {
				t.Errorf("duplicate across pages: %s", r.Title)
			}
			seen[r.Title] = true
			paged = append(paged, r.Title)
		}
	}
	if a, b := strings.Join(paged, "|"), titles(all); a != b {
		t.Errorf("paged order differs:\n%s\n%s", a, b)
	}
}
