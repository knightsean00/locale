package api

import (
	"context"
	"reflect"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
)

func TestParseCollapseThreshold(t *testing.T) {
	for in, want := range map[string]float64{"": 0.95, "off": 0, "OFF": 0, "0": 0, "0.9": 0.9, " 1 ": 1} {
		if got, err := ParseCollapseThreshold(in); err != nil || got != want {
			t.Errorf("%q: got %v %v, want %v", in, got, err, want)
		}
	}
	for _, in := range []string{"abc", "-0.1", "1.5"} {
		if _, err := ParseCollapseThreshold(in); err == nil {
			t.Errorf("%q should be rejected", in)
		}
	}
}

func TestBuildClusters(t *testing.T) {
	nodes := map[int64]dupNode{
		1: {Sources: []int64{4}},
		2: {Sources: []int64{15}, Description: true},
		3: {Sources: []int64{4}},
		4: {Sources: []int64{9}, PriceKnown: true},
		5: {Sources: []int64{9}},
		6: {Sources: []int64{4}},
	}
	edges := []dupEdge{
		{A: 1, B: 2, Score: 1},
		{A: 2, B: 3, Score: 0.99}, // would put two source-4 events together
		{A: 2, B: 4, Score: 0.97},
		{A: 4, B: 5, Score: 0.96}, // source 9 twice
		{A: 5, B: 6, Score: 0.95, Accepted: true},
	}
	got := buildClusters(edges, nil, nodes)
	want := []dupCluster{
		{Members: []int64{1, 2, 4}, Rep: 2, PriceOf: 4},
		{Members: []int64{5, 6}, Rep: 5, PriceOf: 5},
	}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("got %+v\nwant %+v", got, want)
	}

	// a rejected pair between two components keeps them apart
	got = buildClusters([]dupEdge{{A: 1, B: 2, Score: 1}, {A: 2, B: 4, Score: 0.99}}, [][2]int64{{1, 4}}, nodes)
	if len(got) != 1 || !reflect.DeepEqual(got[0].Members, []int64{1, 2}) {
		t.Errorf("rejected pair ignored: %+v", got)
	}
}

type pairFixture struct {
	dice, tm, dice2 int64
}

// seedPair adds to the seed city a Dice and a Ticketmaster listing of one gig
// (the Dice one has a description, the Ticketmaster one a price and a tag)
// and a second Dice listing at the same time.
func seedPair(t *testing.T, tx pgx.Tx, ctx context.Context) pairFixture {
	t.Helper()
	id := func(sql string, args ...any) int64 {
		t.Helper()
		var n int64
		if err := tx.QueryRow(ctx, sql, args...).Scan(&n); err != nil {
			t.Fatalf("%v\n%s", err, sql)
		}
		return n
	}
	diceSrc := id(`SELECT id FROM source WHERE slug = 'zz-dice'`)
	tmSrc := id(`SELECT id FROM source WHERE slug = 'zz-tm'`)
	event := func(title, price string, src int64, key, raw, payload string) int64 {
		ev := id(`INSERT INTO event (title, price_state, attendance_mode) VALUES ($1, $2::price_state, 'offline') RETURNING id`, title, price)
		if price == "known" {
			if _, err := tx.Exec(ctx, `UPDATE event SET price_min = 20, price_max = 20, currency = 'EUR' WHERE id = $1`, ev); err != nil {
				t.Fatal(err)
			}
		}
		if _, err := tx.Exec(ctx, `INSERT INTO event_occurrence (event_id, geog, starts_at_utc, starts_local, tz)
		  SELECT $1, ST_SetSRID(ST_MakePoint(10.60, 50.60), 4326)::geography, x, x AT TIME ZONE 'Europe/Berlin', 'Europe/Berlin'
		  FROM (SELECT date_trunc('hour', now()) + interval '30 hours' AS x) s`, ev); err != nil {
			t.Fatal(err)
		}
		se := id(`INSERT INTO source_event (source_id, observation_key, payload, raw_payload, extraction_method, status)
		  VALUES ($1, $2, $3::jsonb, $4::jsonb, 'api', 'active') RETURNING id`, src, key, payload, raw)
		if _, err := tx.Exec(ctx, `INSERT INTO event_source_link (event_id, source_event_id, is_primary, match_method) VALUES ($1, $2, true, 'exact_id')`, ev, se); err != nil {
			t.Fatal(err)
		}
		return ev
	}
	var f pairFixture
	f.dice = event("Pair Gig", "unknown", diceSrc, "pd1", `{"url":"https://dice.fm/event/pair"}`, `{"description":"A proper description"}`)
	f.tm = event("Pair Gig", "known", tmSrc, "pt1", `{"url":"https://www.ticketmaster.example/pair"}`, `{}`)
	f.dice2 = event("Pair Gig again", "unknown", diceSrc, "pd2", `{"url":"https://dice.fm/event/pair-2"}`, `{}`)
	if _, err := tx.Exec(ctx, `INSERT INTO event_tag (event_id, tag_id, source) SELECT $1, id, 'rule' FROM tag WHERE slug = 'music'`, f.tm); err != nil {
		t.Fatal(err)
	}
	if _, err := tx.Exec(ctx, `REFRESH MATERIALIZED VIEW read_event_link`); err != nil {
		t.Fatal(err)
	}
	return f
}

func candidate(t *testing.T, tx pgx.Tx, ctx context.Context, a, b int64, srcA, srcB int64, score float64, decision string) {
	t.Helper()
	if a > b {
		a, b, srcA, srcB = b, a, srcB, srcA
	}
	_, err := tx.Exec(ctx, `INSERT INTO merge_candidate (a_event_id, b_event_id, score, decision, features)
	  VALUES ($1, $2, $3, $4::review_decision,
	    jsonb_build_object('a', jsonb_build_object('source_ids', jsonb_build_array($5::bigint)),
	                       'b', jsonb_build_object('source_ids', jsonb_build_array($6::bigint)),
	                       'auto_merge_eligible', true))`, a, b, score, decision, srcA, srcB)
	if err != nil {
		t.Fatal(err)
	}
}

func sourceID(t *testing.T, tx pgx.Tx, ctx context.Context, slug string) int64 {
	t.Helper()
	var n int64
	if err := tx.QueryRow(ctx, `SELECT id FROM source WHERE slug = $1`, slug).Scan(&n); err != nil {
		t.Fatal(err)
	}
	return n
}

func TestCollapseCrossSourcePair(t *testing.T) {
	tx, ctx := dbTx(t)
	seed(t, tx, ctx)
	f := seedPair(t, tx, ctx)
	st := NewStore(tx, nil)
	d, m := sourceID(t, tx, ctx, "zz-dice"), sourceID(t, tx, ctx, "zz-tm")
	candidate(t, tx, ctx, f.dice, f.tm, d, m, 1.0, "pending")
	if err := st.RefreshDuplicateClusters(ctx, 0.95); err != nil {
		t.Fatal(err)
	}

	items := listEvents(t, st, ctx, "q=pair+gig")
	var pair []EventItem
	for _, it := range items {
		if it.Title == "Pair Gig" {
			pair = append(pair, it)
		}
	}
	if len(pair) != 1 || titles(items) != "Pair Gig|Pair Gig again" && titles(items) != "Pair Gig again|Pair Gig" {
		t.Fatalf("items = %s", titles(items))
	}
	it := pair[0]
	if it.ID != f.dice || !reflect.DeepEqual(it.MergedIDs, []int64{f.tm}) {
		t.Errorf("representative = %d merged %v, want %d [%d]", it.ID, it.MergedIDs, f.dice, f.tm)
	}
	if len(it.Sources) != 2 || it.Sources[0].Name != "Dice" || it.Sources[1].Name != "Src tm" {
		t.Errorf("sources = %+v", it.Sources)
	}
	if it.Price.State != "known" || it.Price.Min == nil || *it.Price.Min != 20 {
		t.Errorf("price should come from the member that has one: %+v", it.Price)
	}
	if it.Description == nil || *it.Description != "A proper description" {
		t.Errorf("description = %v", it.Description)
	}
	if it.UpcomingCount != 1 || it.IsSeries || len(it.UpcomingTimes) != 1 {
		t.Errorf("one shared start must not look like a series: %+v", it)
	}
	if len(it.Categories) != 1 || it.Categories[0] != "music" {
		t.Errorf("categories are the union of the members: %v", it.Categories)
	}

	// a filter that only the non-representative member satisfies still shows the representative
	free := listEvents(t, st, ctx, "cats=music&q=pair")
	if len(free) != 1 || free[0].ID != f.dice {
		t.Errorf("cats=music: %s", titles(free))
	}

	// asking for the member returns the representative
	rows, _, err := st.Events(ctx, Filter{EventID: f.tm, From: time.Now(), To: time.Now().AddDate(1, 0, 0), Sort: "soon", Limit: 1, IncludeOnline: true})
	if err != nil || len(rows) != 1 || rows[0].EventID != f.dice {
		t.Fatalf("detail by member: %v %+v", err, rows)
	}
	occs, err := st.Occurrences(ctx, f.dice, 50)
	if err != nil || len(occs) != 1 {
		t.Errorf("occurrences of a cluster are deduplicated by instant: %v %d", err, len(occs))
	}
}

func TestCollapseNeverSameSourceOrRejected(t *testing.T) {
	tx, ctx := dbTx(t)
	seed(t, tx, ctx)
	f := seedPair(t, tx, ctx)
	st := NewStore(tx, nil)
	d, m := sourceID(t, tx, ctx, "zz-dice"), sourceID(t, tx, ctx, "zz-tm")
	candidate(t, tx, ctx, f.dice, f.dice2, d, d, 1.0, "pending")
	candidate(t, tx, ctx, f.tm, f.dice, m, d, 1.0, "reject")
	if err := st.RefreshDuplicateClusters(ctx, 0.95); err != nil {
		t.Fatal(err)
	}
	if got := listEvents(t, st, ctx, "q=pair+gig"); len(got) != 3 {
		t.Errorf("same-source and rejected pairs must stay separate: %s", titles(got))
	}
}

func TestCollapseThresholdOffAndBelow(t *testing.T) {
	tx, ctx := dbTx(t)
	seed(t, tx, ctx)
	f := seedPair(t, tx, ctx)
	st := NewStore(tx, nil)
	d, m := sourceID(t, tx, ctx, "zz-dice"), sourceID(t, tx, ctx, "zz-tm")
	candidate(t, tx, ctx, f.dice, f.tm, d, m, 0.96, "pending")

	count := func(threshold float64) int {
		if err := st.RefreshDuplicateClusters(ctx, threshold); err != nil {
			t.Fatal(err)
		}
		return len(listEvents(t, st, ctx, "q=pair+gig"))
	}
	if n := count(0.95); n != 2 {
		t.Errorf("0.96 pair at threshold 0.95: %d items", n)
	}
	if n := count(0.97); n != 3 {
		t.Errorf("0.96 pair at threshold 0.97: %d items", n)
	}
	if n := count(0.95); n != 2 {
		t.Errorf("re-enabled: %d items", n)
	}
	if n := count(0); n != 3 {
		t.Errorf("threshold off: %d items", n)
	}
}
