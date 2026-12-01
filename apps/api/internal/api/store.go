package api

import (
	"context"
	"encoding/json"
	"errors"
	"sync"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

var ErrNotFound = errors.New("not found")

// Querier is satisfied by *pgxpool.Pool and pgx.Tx, so tests can run the
// real queries inside a rolled-back transaction.
type Querier interface {
	Query(ctx context.Context, sql string, args ...any) (pgx.Rows, error)
	QueryRow(ctx context.Context, sql string, args ...any) pgx.Row
	Exec(ctx context.Context, sql string, args ...any) (pgconn.CommandTag, error)
}

// Store is what the HTTP handlers need from the database.
type Store interface {
	Ping(ctx context.Context) error
	City(ctx context.Context, slug string) (*City, error)
	Cities(ctx context.Context) ([]*City, error)
	Categories(ctx context.Context) ([]Category, error)
	Events(ctx context.Context, f Filter) ([]EventRow, bool, error)
	Occurrences(ctx context.Context, eventID int64, limit int) ([]OccurrenceRow, error)
}

type City struct {
	Slug string
	Name string
	TZ   string
	Lat  float64
	Lon  float64
	BBox [4]float64
	Area []byte // simplified boundary as EWKB, for membership tests

	loc *time.Location
}

func (c *City) Loc() *time.Location {
	if c.loc == nil {
		c.loc = loadLocation(c.TZ)
	}
	return c.loc
}

type Category struct {
	Slug  string `json:"slug"`
	Label string `json:"label"`
}

type EventRow struct {
	EventID       int64
	Title         string
	EventStatus   string
	AllCancelled  bool
	Count         int
	Times         []time.Time
	TZ            string
	StartsAt      time.Time
	EndsAt        *time.Time
	LocalDate     string
	LocalTime     string
	TimePrecision string
	Lat, Lon      float64
	VenueID       *int64
	VenueName     *string
	VenueAddress  *string
	PriceState    string
	PriceMin      *float64
	PriceMax      *float64
	Currency      string
	Dist          *float64
	Clustered     bool
	InProgress    bool
	Description   *string
	URL           *string
	Sources       []byte
	SrcVenueName  *string
	SrcVenueAddr  *string
	Categories    []string
	MergedIDs     []int64
}

type OccurrenceRow struct {
	StartsAt      time.Time
	EndsAt        *time.Time
	TZ            string
	LocalDate     string
	LocalTime     string
	TimePrecision string
	Lat, Lon      float64
	Cancelled     bool
	InProgress    bool
}

type PgStore struct {
	db Querier
	// Ping is only available on a pool; nil in transaction-backed tests.
	ping func(context.Context) error

	collapse float64
	grace    time.Duration

	mu     sync.Mutex
	cities map[string]cachedCity
}

type cachedCity struct {
	city *City
	at   time.Time
}

const cityTTL = 5 * time.Minute

func NewStore(db Querier, ping func(context.Context) error) *PgStore {
	return &PgStore{db: db, ping: ping, collapse: DefaultCollapseThreshold, grace: DefaultStartedGrace, cities: map[string]cachedCity{}}
}

// SetStartedGrace sets how long an occurrence with no end stays listed after it starts.
func (s *PgStore) SetStartedGrace(d time.Duration) { s.grace = d }

func (s *PgStore) Ping(ctx context.Context) error {
	if s.ping == nil {
		var one int
		return s.db.QueryRow(ctx, "SELECT 1").Scan(&one)
	}
	return s.ping(ctx)
}

// SetCollapseThreshold sets the duplicate score from which events are shown
// as one; 0 turns collapsing off.
func (s *PgStore) SetCollapseThreshold(t float64) { s.collapse = t }

// RefreshReadModel rebuilds the link-back summary and the duplicate clusters
// without blocking readers.
func (s *PgStore) RefreshReadModel(ctx context.Context) error {
	if _, err := s.db.Exec(ctx, "REFRESH MATERIALIZED VIEW CONCURRENTLY read_event_link"); err != nil {
		return err
	}
	return s.RefreshDuplicateClusters(ctx, s.collapse)
}

func (s *PgStore) City(ctx context.Context, slug string) (*City, error) {
	s.mu.Lock()
	c, ok := s.cities[slug]
	s.mu.Unlock()
	if ok && time.Since(c.at) < cityTTL {
		return c.city, nil
	}
	city := &City{Slug: slug}
	err := s.db.QueryRow(ctx, `
SELECT slug, name, tz,
  ST_Y(centroid::geometry), ST_X(centroid::geometry),
  ST_XMin(boundary::geometry), ST_YMin(boundary::geometry),
  ST_XMax(boundary::geometry), ST_YMax(boundary::geometry),
  ST_AsEWKB(ST_SimplifyPreserveTopology(boundary::geometry, $2::float8))
FROM city WHERE slug = $1 AND enabled`, slug, simplifyDegrees).Scan(
		&city.Slug, &city.Name, &city.TZ, &city.Lat, &city.Lon,
		&city.BBox[0], &city.BBox[1], &city.BBox[2], &city.BBox[3], &city.Area)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	s.mu.Lock()
	s.cities[slug] = cachedCity{city, time.Now()}
	s.mu.Unlock()
	return city, nil
}

// Cities lists the enabled cities by name; Area is left empty.
func (s *PgStore) Cities(ctx context.Context) ([]*City, error) {
	rows, err := s.db.Query(ctx, `
SELECT slug, name, tz,
  ST_Y(centroid::geometry), ST_X(centroid::geometry),
  ST_XMin(boundary::geometry), ST_YMin(boundary::geometry),
  ST_XMax(boundary::geometry), ST_YMax(boundary::geometry)
FROM city WHERE enabled ORDER BY name, slug`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []*City{}
	for rows.Next() {
		c := &City{}
		if err := rows.Scan(&c.Slug, &c.Name, &c.TZ, &c.Lat, &c.Lon,
			&c.BBox[0], &c.BBox[1], &c.BBox[2], &c.BBox[3]); err != nil {
			return nil, err
		}
		out = append(out, c)
	}
	return out, rows.Err()
}

func (s *PgStore) Categories(ctx context.Context) ([]Category, error) {
	rows, err := s.db.Query(ctx, `SELECT slug, label FROM tag WHERE kind = 'category' ORDER BY label`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Category{}
	for rows.Next() {
		var c Category
		if err := rows.Scan(&c.Slug, &c.Label); err != nil {
			return nil, err
		}
		out = append(out, c)
	}
	return out, rows.Err()
}

// Events returns up to f.Limit rows and whether more exist.
func (s *PgStore) Events(ctx context.Context, f Filter) ([]EventRow, bool, error) {
	sql, args := BuildEventsQuery(f)
	rows, err := s.db.Query(ctx, sql, args...)
	if err != nil {
		return nil, false, err
	}
	defer rows.Close()
	var out []EventRow
	for rows.Next() {
		var r EventRow
		var longRun bool // sort key only
		if err := rows.Scan(&r.EventID, &r.Count, &r.AllCancelled, &r.Times,
			&r.Title, &r.EventStatus, &r.TZ, &r.StartsAt, &r.EndsAt,
			&r.LocalDate, &r.LocalTime, &r.TimePrecision, &r.Lat, &r.Lon,
			&r.VenueID, &r.VenueName, &r.VenueAddress,
			&r.PriceState, &r.PriceMin, &r.PriceMax, &r.Currency, &r.Dist, &r.Clustered, &r.InProgress, &longRun,
			&r.Description, &r.URL, &r.Sources, &r.SrcVenueName, &r.SrcVenueAddr, &r.Categories, &r.MergedIDs); err != nil {
			return nil, false, err
		}
		out = append(out, r)
	}
	if err := rows.Err(); err != nil {
		return nil, false, err
	}
	more := len(out) > f.Limit
	if more {
		out = out[:f.Limit]
	}
	return out, more, nil
}

// Occurrences lists the visible occurrences (not yet over) of an event and of its duplicate
// cluster, one per start instant for clustered members.
func (s *PgStore) Occurrences(ctx context.Context, eventID int64, limit int) ([]OccurrenceRow, error) {
	rows, err := s.db.Query(ctx, `
SELECT starts_at_utc, ends_at_utc, tz, to_char(local_date, 'YYYY-MM-DD'), to_char(local_time, 'HH24:MI'), time_precision::text,
  lat, lon, is_cancelled, starts_at_utc <= now()
FROM (
  SELECT DISTINCT ON (CASE WHEN dc.event_id IS NULL THEN r.occurrence_id ELSE -extract(epoch FROM r.starts_at_utc)::bigint END)
    r.*
  FROM read_occurrence r LEFT JOIN read_duplicate_cluster dc ON dc.event_id = r.event_id
  WHERE r.event_id IN (SELECT d.event_id FROM read_duplicate_cluster d WHERE d.representative_id = $1
                       UNION ALL SELECT $1::bigint)
    AND (`+visibleUntil("$3")+`) > now()
  ORDER BY CASE WHEN dc.event_id IS NULL THEN r.occurrence_id ELSE -extract(epoch FROM r.starts_at_utc)::bigint END,
    r.occurrence_id
) o ORDER BY starts_at_utc, occurrence_id LIMIT $2`, eventID, limit, s.grace.Seconds())
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []OccurrenceRow
	for rows.Next() {
		var o OccurrenceRow
		if err := rows.Scan(&o.StartsAt, &o.EndsAt, &o.TZ, &o.LocalDate, &o.LocalTime, &o.TimePrecision, &o.Lat, &o.Lon, &o.Cancelled, &o.InProgress); err != nil {
			return nil, err
		}
		out = append(out, o)
	}
	return out, rows.Err()
}

type sourceLink struct {
	Name string `json:"name"`
	URL  string `json:"url"`
}

func parseSources(b []byte) []sourceLink {
	var in []sourceLink
	if len(b) == 0 || json.Unmarshal(b, &in) != nil {
		return nil
	}
	return in
}
