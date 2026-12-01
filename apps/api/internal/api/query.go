package api

import (
	"fmt"
	"strings"
	"time"
)

// simplifyDegrees is the boundary simplification used for city membership
// tests; about 80 m, which keeps ST_Covers fast on a 10k-vertex polygon.
const simplifyDegrees = 0.0007

// argList hands out numbered placeholders so user input only ever travels
// as a bound parameter.
type argList struct{ args []any }

func (a *argList) add(v any) string {
	a.args = append(a.args, v)
	return fmt.Sprintf("$%d", len(a.args))
}

var orderBy = map[string]string{
	"soon": "long_run, (CASE WHEN long_run THEN ends_at_utc END), starts_at_utc, event_id",
	"near": "dist NULLS LAST, starts_at_utc, event_id",
	"az":   "lower(title), event_id",
	"price_asc": "(price_state = 'unknown'), " +
		"(CASE price_state WHEN 'free' THEN 0 ELSE price_min END) NULLS LAST, starts_at_utc, event_id",
	"price_desc": "(price_state = 'unknown'), " +
		"(CASE price_state WHEN 'free' THEN 0 ELSE COALESCE(price_max, price_min) END) DESC NULLS LAST, starts_at_utc, event_id",
}

// likePattern builds a contains-pattern with LIKE metacharacters escaped.
func likePattern(q string) string {
	r := strings.NewReplacer(`\`, `\\`, `%`, `\%`, `_`, `\_`)
	return "%" + r.Replace(q) + "%"
}

const (
	localLayout = "2006-01-02T15:04:05"
	// Zone offsets run from UTC-12 to UTC+14, so a local start is within
	// these bounds of its instant; they keep occ_starts_ix usable.
	maxZoneAhead  = 14 * time.Hour
	maxZoneBehind = 12 * time.Hour
)

// visibleUntil is the instant an occurrence stops being shown: its stated
// end, or the start plus grace when it has none (or an end that is not after
// the start). graceSecs is a placeholder holding the grace in seconds.
func visibleUntil(graceSecs string) string {
	return "CASE WHEN r.ends_at_utc > r.starts_at_utc THEN r.ends_at_utc " +
		"ELSE r.starts_at_utc + make_interval(secs => " + graceSecs + "::float8) END"
}

// timeConds builds the window conditions: an occurrence matches [from, to)
// when it starts before to and is still visible after from. A local bound is
// matched against the occurrence's own local clock, with a loose instant
// bound alongside.
func timeConds(a *argList, f Filter) []string {
	var conds []string
	vu := visibleUntil(a.add(f.Grace.Seconds()))
	if f.FromLocal {
		conds = append(conds,
			"(("+vu+") AT TIME ZONE r.tz) > "+a.add(f.From.Format(localLayout))+"::timestamp",
			"("+vu+") > "+a.add(f.From.Add(-maxZoneAhead))+"::timestamptz")
	} else {
		conds = append(conds, "("+vu+") > "+a.add(f.From)+"::timestamptz")
	}
	if f.ToLocal {
		conds = append(conds,
			"r.starts_local < "+a.add(f.To.Format(localLayout))+"::timestamp",
			"r.starts_at_utc < "+a.add(f.To.Add(maxZoneBehind))+"::timestamptz")
	} else {
		conds = append(conds, "r.starts_at_utc < "+a.add(f.To)+"::timestamptz")
	}
	return conds
}

// longRunAfter is the stated span beyond which a started occurrence counts as
// a long run: it sorts after everything else under the soon order.
const longRunAfter = 24 * time.Hour

// longRun is true for an occurrence that has already started (by the later of
// the window start and now) and states a span over longRunAfter.
func longRun(a *argList, f Filter) string {
	span := "COALESCE(n.ends_at_utc - n.starts_at_utc > make_interval(secs => " + a.add(longRunAfter.Seconds()) + "::float8), false)"
	if f.FromLocal {
		return "(n.starts_local < GREATEST(" + a.add(f.From.Format(localLayout)) + "::timestamp, now() AT TIME ZONE n.tz) AND " + span + ")"
	}
	return "(n.starts_at_utc < GREATEST(" + a.add(f.From) + "::timestamptz, now()) AND " + span + ")"
}

// BuildEventsQuery returns the paged, one-row-per-event query for f. It
// fetches Limit+1 rows so the caller can tell whether another page exists.
func BuildEventsQuery(f Filter) (string, []any) {
	a := &argList{}
	conds := timeConds(a, f)
	if f.EventID != 0 {
		id := a.add(f.EventID)
		conds = append(conds, `r.event_id IN (
      SELECT d.event_id FROM read_duplicate_cluster d
      WHERE d.representative_id = (SELECT x.representative_id FROM read_duplicate_cluster x WHERE x.event_id = `+id+`::bigint)
      UNION ALL SELECT `+id+`::bigint)`)
	}
	if c := f.City; c != nil {
		conds = append(conds,
			fmt.Sprintf("r.geog && ST_MakeEnvelope(%s::float8, %s::float8, %s::float8, %s::float8, 4326)::geography",
				a.add(c.BBox[0]), a.add(c.BBox[1]), a.add(c.BBox[2]), a.add(c.BBox[3])),
			"ST_Covers(ST_GeomFromEWKB("+a.add(c.Area)+"::bytea), r.geog::geometry)")
	}
	if b := f.BBox; b != nil {
		conds = append(conds, fmt.Sprintf("r.geog && ST_MakeEnvelope(%s::float8, %s::float8, %s::float8, %s::float8, 4326)::geography",
			a.add(b[0]), a.add(b[1]), a.add(b[2]), a.add(b[3])))
	}
	point := ""
	if f.Point != nil {
		point = fmt.Sprintf("ST_SetSRID(ST_MakePoint(%s::float8, %s::float8), 4326)::geography",
			a.add(f.Point.Lon), a.add(f.Point.Lat))
	}
	if f.MaxDistM != nil {
		conds = append(conds, fmt.Sprintf("ST_DWithin(r.geog, %s, %s::float8)", point, a.add(float64(*f.MaxDistM))))
	}
	if f.TodFrom != "" {
		conds = append(conds, "r.local_time >= "+a.add(f.TodFrom)+"::time")
	}
	if f.TodTo != "" {
		conds = append(conds, "r.local_time <= "+a.add(f.TodTo)+"::time")
	}
	if len(f.Days) > 0 {
		conds = append(conds, "r.local_date = ANY("+a.add(f.Days)+"::date[])")
	}
	if f.Free {
		conds = append(conds, "r.price_state = 'free'")
	}
	if !f.IncludeOnline {
		conds = append(conds, "r.attendance_mode <> 'online'")
	}
	if len(f.Cats) > 0 {
		conds = append(conds, `EXISTS (SELECT 1 FROM event_tag et JOIN tag t ON t.id = et.tag_id
  WHERE et.event_id = r.event_id AND t.kind = 'category' AND t.slug = ANY(`+a.add(f.Cats)+`::text[]))`)
	}
	if len(f.ExcludeCats) > 0 {
		conds = append(conds, `NOT EXISTS (SELECT 1 FROM event_tag et JOIN tag t ON t.id = et.tag_id
  WHERE et.event_id = r.event_id AND t.kind = 'category' AND t.slug = ANY(`+a.add(f.ExcludeCats)+`::text[]))`)
	}
	if f.Q != "" {
		p := a.add(likePattern(f.Q))
		conds = append(conds, fmt.Sprintf("(r.title ILIKE %s OR r.venue_name ILIKE %s)", p, p))
	}

	dist := "NULL::float8"
	if point != "" {
		dist = "ST_Distance(n.geog, " + point + ")"
	}
	order := orderBy[f.Sort]
	longRunExpr := longRun(a, f)
	limit, offset := a.add(f.Limit+1), a.add(f.Offset)

	// Cluster members are folded into their representative after the first
	// grouping, so the cluster table is probed once per event rather than once
	// per occurrence (the planner underestimates the city filter and would
	// rescan the table for every occurrence). Equal start instants of
	// different members count once. OFFSET 0 on the first-occurrence lookup
	// stops the planner from flattening it into a hash join that scans every
	// upcoming occurrence.
	sql := `WITH m AS MATERIALIZED (
  SELECT r.occurrence_id, r.event_id, r.starts_at_utc, r.is_cancelled
  FROM read_occurrence r
  WHERE ` + strings.Join(conds, "\n    AND ") + `
), g0 AS (
  SELECT event_id, count(*) AS cnt, bool_and(is_cancelled) AS all_cancelled,
    (array_agg(occurrence_id ORDER BY starts_at_utc, occurrence_id))[1] AS first_occ,
    array_agg(starts_at_utc ORDER BY starts_at_utc, occurrence_id) AS times
  FROM m GROUP BY event_id
), g1 AS (
  SELECT g0.*, COALESCE(dc.representative_id, g0.event_id) AS rep,
    dc.event_id IS NOT NULL AS clustered, dc.price_event_id
  FROM g0 LEFT JOIN read_duplicate_cluster dc ON dc.event_id = g0.event_id
), g AS (
  SELECT rep AS event_id,
    CASE WHEN count(*) = 1 THEN sum(cnt)::bigint
      ELSE (SELECT count(DISTINCT t) FROM g1 x, unnest(x.times) t WHERE x.rep = g1.rep) END AS cnt,
    bool_and(all_cancelled) AS all_cancelled,
    bool_or(clustered) AS clustered, min(price_event_id) AS price_event_id,
    (array_agg(first_occ ORDER BY times[1], first_occ))[1] AS first_occ,
    CASE WHEN count(*) = 1 THEN min(times)
      ELSE (SELECT array_agg(t ORDER BY t) FROM g1 x, unnest(x.times) t WHERE x.rep = g1.rep) END AS times
  FROM g1 GROUP BY rep
), q AS (
  SELECT g.event_id, g.cnt, g.all_cancelled, g.times,
    er.title, er.status AS event_status, n.tz, n.starts_at_utc, n.ends_at_utc,
    to_char(n.local_date, 'YYYY-MM-DD') AS local_date,
    to_char(n.local_time, 'HH24:MI') AS local_time, n.time_precision::text AS time_precision,
    n.lat, n.lon, n.venue_id, n.venue_name, n.venue_address,
    pe.price_state, pe.price_min::float8 AS price_min, pe.price_max::float8 AS price_max, pe.currency,
    ` + dist + ` AS dist, g.clustered, n.starts_at_utc <= now() AS in_progress,
    ` + longRunExpr + ` AS long_run
  FROM g
  CROSS JOIN LATERAL (SELECT * FROM read_occurrence x WHERE x.occurrence_id = g.first_occ OFFSET 0) n
  JOIN event er ON er.id = g.event_id
  JOIN event pe ON pe.id = COALESCE(g.price_event_id, g.event_id)
), p AS (
  SELECT * FROM q ORDER BY ` + order + ` LIMIT ` + limit + ` OFFSET ` + offset + `
)
SELECT p.*, l.description, l.url, l.sources, l.venue_name AS src_venue_name, l.venue_address AS src_venue_address,
  COALESCE((SELECT array_agg(DISTINCT t.slug ORDER BY t.slug) FROM event_tag et JOIN tag t ON t.id = et.tag_id
    WHERE et.event_id IN (SELECT p.event_id UNION ALL SELECT d.event_id FROM read_duplicate_cluster d WHERE p.clustered AND d.representative_id = p.event_id)
      AND t.kind = 'category'), '{}') AS categories,
  COALESCE((SELECT array_agg(d.event_id ORDER BY d.event_id) FROM read_duplicate_cluster d
    WHERE p.clustered AND d.representative_id = p.event_id AND d.event_id <> p.event_id), '{}') AS merged_ids
FROM p LEFT JOIN LATERAL (
  SELECT
    (array_agg(k.description ORDER BY k.other, k.event_id) FILTER (WHERE k.description IS NOT NULL))[1] AS description,
    (array_agg(k.url ORDER BY k.other, k.event_id) FILTER (WHERE k.url IS NOT NULL))[1] AS url,
    (array_agg(k.venue_name ORDER BY k.other, k.event_id) FILTER (WHERE k.venue_name IS NOT NULL))[1] AS venue_name,
    (array_agg(k.venue_address ORDER BY k.other, k.event_id) FILTER (WHERE k.venue_name IS NOT NULL))[1] AS venue_address,
    COALESCE(jsonb_agg(s.e ORDER BY k.other, k.event_id, s.n) FILTER (WHERE s.e IS NOT NULL), '[]'::jsonb) AS sources
  FROM (
    SELECT x.*, (x.event_id <> p.event_id) AS other FROM read_event_link x
    WHERE x.event_id IN (SELECT p.event_id UNION ALL SELECT d.event_id FROM read_duplicate_cluster d WHERE p.clustered AND d.representative_id = p.event_id)
  ) k
  LEFT JOIN LATERAL jsonb_array_elements(k.sources) WITH ORDINALITY AS s(e, n) ON true
) l ON true
ORDER BY ` + order
	return sql, a.args
}
