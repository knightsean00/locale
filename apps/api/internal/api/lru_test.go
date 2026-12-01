package api

import (
	"testing"
	"time"
)

func TestLRUEvictsOldestAndExpires(t *testing.T) {
	c := newLRU[int](2, time.Minute)
	now := time.Now()
	c.now = func() time.Time { return now }
	c.Put("a", 1)
	c.Put("b", 2)
	c.Get("a")
	c.Put("c", 3)
	if _, ok := c.Get("b"); ok {
		t.Error("b should have been evicted")
	}
	if v, ok := c.Get("a"); !ok || v != 1 {
		t.Error("a should survive")
	}
	now = now.Add(2 * time.Minute)
	if _, ok := c.Get("a"); ok {
		t.Error("a should have expired")
	}
}
