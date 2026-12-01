package api

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"strconv"
	"strings"
)

// DefaultCollapseThreshold is the merge_candidate score from which a
// cross-source pair is shown as one event.
const DefaultCollapseThreshold = 0.95

// ParseCollapseThreshold reads LOCALE_DEDUP_COLLAPSE_THRESHOLD. Empty means the
// default; "off" and 0 return 0, which disables collapsing.
func ParseCollapseThreshold(s string) (float64, error) {
	s = strings.TrimSpace(strings.ToLower(s))
	switch s {
	case "":
		return DefaultCollapseThreshold, nil
	case "off":
		return 0, nil
	}
	v, err := strconv.ParseFloat(s, 64)
	if err != nil || v < 0 || v > 1 {
		return 0, fmt.Errorf("collapse threshold %q: want a number in [0,1] or \"off\"", s)
	}
	return v, nil
}

// dupEdge is a merge_candidate pair that may be collapsed.
type dupEdge struct {
	A, B     int64
	Score    float64
	Accepted bool
}

// dupNode is what picks a cluster's representative.
type dupNode struct {
	Sources     []int64
	Description bool
	PriceKnown  bool
}

type dupCluster struct {
	Members []int64 // ascending
	Rep     int64
	PriceOf int64
}

// buildClusters joins edges into clusters, highest score first. Accepted pairs
// always join. Any other pair joins only if both sides have disjoint source
// sets and no rejected pair runs between them, so a chain can never put two
// events of one source into a cluster.
func buildClusters(edges []dupEdge, rejected [][2]int64, nodes map[int64]dupNode) []dupCluster {
	sort.Slice(edges, func(i, j int) bool {
		x, y := edges[i], edges[j]
		switch {
		case x.Accepted != y.Accepted:
			return x.Accepted
		case x.Score != y.Score:
			return x.Score > y.Score
		case x.A != y.A:
			return x.A < y.A
		}
		return x.B < y.B
	})
	type comp struct {
		members []int64
		sources map[int64]bool
	}
	of := map[int64]*comp{}
	get := func(id int64) *comp {
		if c, ok := of[id]; ok {
			return c
		}
		c := &comp{members: []int64{id}, sources: map[int64]bool{}}
		for _, s := range nodes[id].Sources {
			c.sources[s] = true
		}
		of[id] = c
		return c
	}
	blocked := map[[2]int64]bool{}
	for _, p := range rejected {
		blocked[p], blocked[[2]int64{p[1], p[0]}] = true, true
	}
	for _, e := range edges {
		ca, cb := get(e.A), get(e.B)
		if ca == cb {
			continue
		}
		if !e.Accepted && !compatible(ca.members, ca.sources, cb.members, cb.sources, blocked) {
			continue
		}
		if len(ca.members) < len(cb.members) {
			ca, cb = cb, ca
		}
		ca.members = append(ca.members, cb.members...)
		for s := range cb.sources {
			ca.sources[s] = true
		}
		for _, m := range cb.members {
			of[m] = ca
		}
	}

	var out []dupCluster
	seen := map[*comp]bool{}
	for _, c := range of {
		if seen[c] || len(c.members) < 2 {
			continue
		}
		seen[c] = true
		m := append([]int64(nil), c.members...)
		sort.Slice(m, func(i, j int) bool { return m[i] < m[j] })
		rep := pickBest(m, nodes)
		priceOf := rep
		if !nodes[rep].PriceKnown {
			for _, id := range m {
				if nodes[id].PriceKnown {
					priceOf = id
					break
				}
			}
		}
		out = append(out, dupCluster{Members: m, Rep: rep, PriceOf: priceOf})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Members[0] < out[j].Members[0] })
	return out
}

func compatible(am []int64, as map[int64]bool, bm []int64, bs map[int64]bool, blocked map[[2]int64]bool) bool {
	for s := range bs {
		if as[s] {
			return false
		}
	}
	for _, a := range am {
		for _, b := range bm {
			if blocked[[2]int64{a, b}] {
				return false
			}
		}
	}
	return true
}

// pickBest prefers a description, then a known price, then the most sources,
// then the lowest id. members must be ascending.
func pickBest(members []int64, nodes map[int64]dupNode) int64 {
	best := members[0]
	for _, id := range members[1:] {
		if better(nodes[id], nodes[best]) {
			best = id
		}
	}
	return best
}

func better(x, y dupNode) bool {
	switch {
	case x.Description != y.Description:
		return x.Description
	case x.PriceKnown != y.PriceKnown:
		return x.PriceKnown
	}
	return len(x.Sources) > len(y.Sources)
}

// RefreshDuplicateClusters recomputes read_duplicate_cluster from
// merge_candidate. A threshold of 0 empties it. It reads read_event_link, so
// refresh that first.
func (s *PgStore) RefreshDuplicateClusters(ctx context.Context, threshold float64) error {
	var clusters []dupCluster
	if threshold > 0 {
		var err error
		if clusters, err = s.loadClusters(ctx, threshold); err != nil {
			return err
		}
	}
	ids, reps, prices := []int64{}, []int64{}, []int64{}
	for _, c := range clusters {
		for _, m := range c.Members {
			ids, reps, prices = append(ids, m), append(reps, c.Rep), append(prices, c.PriceOf)
		}
	}
	// One statement so readers never see a half-replaced table. The delete and
	// the upsert touch disjoint rows.
	_, err := s.db.Exec(ctx, `
WITH gone AS (DELETE FROM read_duplicate_cluster WHERE event_id <> ALL($1::bigint[]))
INSERT INTO read_duplicate_cluster (event_id, representative_id, price_event_id)
SELECT * FROM unnest($1::bigint[], $2::bigint[], $3::bigint[])
ON CONFLICT (event_id) DO UPDATE
  SET representative_id = EXCLUDED.representative_id, price_event_id = EXCLUDED.price_event_id`,
		ids, reps, prices)
	return err
}

func (s *PgStore) loadClusters(ctx context.Context, threshold float64) ([]dupCluster, error) {
	rows, err := s.db.Query(ctx, `
SELECT a_event_id, b_event_id, score::float8, decision = 'merge',
  features -> 'a' -> 'source_ids', features -> 'b' -> 'source_ids'
FROM merge_candidate
WHERE decision = 'merge'
   OR (decision = 'pending' AND score >= $1 AND COALESCE((features ->> 'auto_merge_eligible')::boolean, false))`,
		threshold)
	if err != nil {
		return nil, err
	}
	var edges []dupEdge
	nodes := map[int64]dupNode{}
	for rows.Next() {
		var e dupEdge
		var sa, sb []byte
		if err := rows.Scan(&e.A, &e.B, &e.Score, &e.Accepted, &sa, &sb); err != nil {
			rows.Close()
			return nil, err
		}
		edges = append(edges, e)
		nodes[e.A] = dupNode{Sources: parseIDs(sa)}
		nodes[e.B] = dupNode{Sources: parseIDs(sb)}
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if len(edges) == 0 {
		return nil, nil
	}

	ids := make([]int64, 0, len(nodes))
	for id := range nodes {
		ids = append(ids, id)
	}
	info, err := s.db.Query(ctx, `
SELECT e.id, l.description IS NOT NULL, e.price_state <> 'unknown'
FROM event e LEFT JOIN read_event_link l ON l.event_id = e.id
WHERE e.id = ANY($1::bigint[])`, ids)
	if err != nil {
		return nil, err
	}
	for info.Next() {
		var id int64
		var desc, price bool
		if err := info.Scan(&id, &desc, &price); err != nil {
			info.Close()
			return nil, err
		}
		n := nodes[id]
		n.Description, n.PriceKnown = desc, price
		nodes[id] = n
	}
	info.Close()
	if err := info.Err(); err != nil {
		return nil, err
	}

	rej, err := s.db.Query(ctx, `
SELECT a_event_id, b_event_id FROM merge_candidate
WHERE decision IN ('reject', 'split') AND a_event_id = ANY($1::bigint[]) AND b_event_id = ANY($1::bigint[])`, ids)
	if err != nil {
		return nil, err
	}
	defer rej.Close()
	var rejected [][2]int64
	for rej.Next() {
		var p [2]int64
		if err := rej.Scan(&p[0], &p[1]); err != nil {
			return nil, err
		}
		rejected = append(rejected, p)
	}
	if err := rej.Err(); err != nil {
		return nil, err
	}
	return buildClusters(edges, rejected, nodes), nil
}

func parseIDs(b []byte) []int64 {
	var out []int64
	if len(b) == 0 || json.Unmarshal(b, &out) != nil {
		return nil
	}
	return out
}
