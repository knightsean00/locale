package api

import (
	"html"
	"regexp"
	"strings"
	"unicode"
)

var (
	reBlockTags  = regexp.MustCompile(`(?is)<(script|style)\b.*?</(script|style)\s*>`)
	reBreakTags  = regexp.MustCompile(`(?i)<\s*(br|/p|/div|/li|/h[1-6]|p|li)\b[^>]*>`)
	reTags       = regexp.MustCompile(`(?s)</?[a-zA-Z][^>]*>|<!--.*?-->`)
	reImage      = regexp.MustCompile(`!\[([^\]]*)\]\([^)]*\)`)
	reLink       = regexp.MustCompile(`\[([^\]]+)\]\([^)]*\)`)
	reBold       = regexp.MustCompile(`(\*\*|__)(.+?)(\*\*|__)`)
	reItalicStar = regexp.MustCompile(`\*([^*\s][^*]*?)\*`)
	reHeading    = regexp.MustCompile(`(?m)^\s{0,3}#{1,6}\s+`)
	reListMark   = regexp.MustCompile(`(?m)^\s*([-*+]|\d+\.)\s+`)
	reQuote      = regexp.MustCompile(`(?m)^\s*>+\s?`)
	reCode       = regexp.MustCompile("`+")
	reStrike     = regexp.MustCompile(`~~(.+?)~~`)
)

// PlainText turns a source description holding markdown, HTML and emoji
// into clean single-spaced text. It returns "" when nothing readable is left.
func PlainText(s string) string {
	if s == "" {
		return ""
	}
	s = reBlockTags.ReplaceAllString(s, " ")
	s = reBreakTags.ReplaceAllString(s, "\n")
	s = reTags.ReplaceAllString(s, "")
	s = html.UnescapeString(s)
	s = reImage.ReplaceAllString(s, "$1")
	s = reLink.ReplaceAllString(s, "$1")
	s = reHeading.ReplaceAllString(s, "")
	s = reQuote.ReplaceAllString(s, "")
	s = reListMark.ReplaceAllString(s, "")
	s = reBold.ReplaceAllString(s, "$2")
	s = reStrike.ReplaceAllString(s, "$1")
	s = reItalicStar.ReplaceAllString(s, "$1")
	s = reCode.ReplaceAllString(s, "")
	s = strings.Map(func(r rune) rune {
		switch {
		case isEmoji(r):
			return -1
		case unicode.IsSpace(r), r == 0xA0, r == 0x200B, r == 0xFEFF:
			return ' '
		case unicode.IsControl(r):
			return -1
		}
		return r
	}, s)
	return strings.Join(strings.Fields(s), " ")
}

// Truncate cuts s to at most max runes at a word boundary, adding an ellipsis.
func Truncate(s string, max int) string {
	r := []rune(s)
	if len(r) <= max {
		return s
	}
	cut := string(r[:max])
	if i := strings.LastIndex(cut, " "); i > max/2 {
		cut = cut[:i]
	}
	return strings.TrimRight(cut, " .,;:-") + "…"
}

func isEmoji(r rune) bool {
	switch {
	case r >= 0x1F000 && r <= 0x1FAFF,
		r >= 0x2600 && r <= 0x27BF,
		r >= 0x2B00 && r <= 0x2BFF,
		r >= 0xFE00 && r <= 0xFE0F,
		r >= 0xE0000 && r <= 0xE007F,
		r == 0x200D, r == 0x20E3, r == 0x2B50, r == 0x203C, r == 0x2049:
		return true
	}
	return false
}
