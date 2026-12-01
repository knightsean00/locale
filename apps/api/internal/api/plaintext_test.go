package api

import "testing"

func TestPlainText(t *testing.T) {
	cases := []struct{ name, in, want string }{
		{"bold and emoji", "**Doors 7pm** \U0001F389 free entry ✨", "Doors 7pm free entry"},
		{"html", "<p>Hello&nbsp;<b>world</b></p><script>x()</script><p>Second &amp; last</p>", "Hello world Second & last"},
		{"links", "See [the site](https://example.com/a?b=1) and ![pic](x.png) now", "See the site and pic now"},
		{"lists and headings", "# Title\n\n- one\n* two\n1. three", "Title one two three"},
		{"whitespace", "a \n\n\t b  c", "a b c"},
		{"keeps accents and currency", "Café £5 ’quoted’", "Café £5 ’quoted’"},
		{"snake_case survives", "use my_file_name here", "use my_file_name here"},
		{"only markup", "**  **\U0001F389", ""},
		{"empty", "", ""},
	}
	for _, c := range cases {
		if got := PlainText(c.in); got != c.want {
			t.Errorf("%s: got %q want %q", c.name, got, c.want)
		}
	}
}

func TestTruncate(t *testing.T) {
	if got := Truncate("short", 10); got != "short" {
		t.Errorf("got %q", got)
	}
	got := Truncate("alpha beta gamma delta", 14)
	if got != "alpha beta…" {
		t.Errorf("got %q", got)
	}
}
