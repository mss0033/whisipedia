"""Pages of ZIM archives that are not documents: one rule, read by everything that lists pages.

Stack Exchange archives hold one page per tag and per page of every list ("questions/tagged/first-aid",
"questions_page=10", "users_page=3") and one per user ("users/12936469/hog-rider": a name and a join
date, about three in ten of the 46.9 M pages); iFixit's hold a profile page per user
("User/1554889/einstein"); a web archive keeps third-party frames and print copies as pages.

**One rule** (:class:`JunkRule`, one per source, from :func:`junk_rule`): a full match of the *entry
path inside its book* against the source's patterns (``access.skip_paths`` in the registry, else
:data:`DEFAULT_SKIP_PATHS`). The Kiwix refine leaves such a page out; search, the Oracle's title pins,
the embedder, Random (the catalog's and the ZIM's own), the start page and What's New drop one that
an older refine kept. They all ask the same object, so they cannot drift apart again (trawl
2026-11-10, data-quality 01/04: Random had its own shorter list, and search also tried an id with its
first segment removed for *every* source, which in a single crawled site is the host, not a book).
A bundle's native id is ``<book>/<entry path>`` (:func:`prefixes_books`); only there is the first
segment taken off.

Every pattern was measured on the real Refinery before it was added (ops note ``P1-dry-run.md`` of the
same trawl): a pattern acts in the adapter at the next routine refine of every ZIM source, so one that
matches real documents deletes them.

:func:`rules_stamp` names the rule a source was refined under (in the seal of its refined copy), so
the library can list the sources an older rule refined (``wsp index stale``).

A crawler's capture of a bot check (:func:`is_bot_wall`) is found by its text and left out the same way.
"""

from __future__ import annotations

import hashlib
import html as htmllib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import cast

from wsp_core.model import SourceSpec

ZIM_ADAPTER = "kiwix-opds"  # the adapter whose native ids are ZIM entry paths: the rule is for its sources

DEFAULT_SKIP_PATHS: tuple[str, ...] = (
    r"(?:questions|users|tags|badges|unanswered)_page=\d+",
    r"questions/tagged/[^/]+",  # every question with a tag, page by page ("first-aid_page=3")
    # iFixit's user profiles: a name, a handle, a reputation and a join date. Famous names are popular
    # user names: "Einstein" led with one, and all ten hits for "Albert Einstien" were profiles, each
    # once per language edition (2026-11-05 deep dive). MediaWiki's "User:Name" pages do not match.
    r"User/\d+/[^/]+",
    # mwoffliner's resources: a page there describes a file and often holds only the wiki's menus.
    # Appropedia's 15, titled "null", led meaning-based search for "running fix" (2026-10-16).
    r"_assets_/.+",
    # A web archive's (zimit) copies of third-party frames: a robot check, a map, a player or a share
    # button the crawl could not capture. Each is a page with no text; the trawler found Cloudflare's
    # challenge frame and GitHub buttons listed as documents (2026-10-17 gap census).
    r"[^/]*\.fuzzy\.replayweb\.page/.*",
    r"(?:www\.)?google\.[a-z.]+/(?:recaptcha|maps(?:/d)?/embed)(?:[/?].*)?",
    r"challenges\.cloudflare\.com/.*",
    r"ghbtns\.com/.*",
    r"(?:embed\.spotify\.com|platform\.twitter\.com|player\.vimeo\.com|www\.facebook\.com/plugins)/.*",
    r"(?:www\.)?youtube(?:-nocookie)?\.com/embed/.*",
    r"docs\.google\.com/.+/pubchart.*",
    r"[^?]+/media/oembed\?.*",  # Drupal's embedded-video frame
    # --- trawl 2026-11-10 (data-quality 01, 04, 13). Each was counted per source on the real Refinery
    # and forty matches of each read by eye before it was added (P1-dry-run.md); the numbers are
    # documents of the copies refined before it. A pattern that starts with a host's name matches
    # only what a crawl stored under that host. The three that start with *any* host-like segment
    # (tag archives, search results, cdn-cgi) could also match a book whose first path segment has a
    # dot ("node.js/tag/x/" in DevDocs) or a site that keeps real pages at such an address
    # ("git-scm.com/tag/v2.0/"): none does in today's 129 sources, and a new source whose pages they
    # would take needs its own ``access.skip_paths``.
    # Stack Exchange (sotoki) user profiles, "users/12936469/hog-rider": a name, a reputation and a
    # join date. About 14 M of the source's 46.9 M documents; "User Hog Rider" led its own search.
    # A question's author link still opens the profile, from the ZIM (``Library.exists``).
    r"users/\d+(?:/[^/]*)?",
    # Comment and login frames: "We were unable to load Disqus" was 489 of devhints' 836 documents
    # and all three random draws; the Army's sign-on page 1,303 of armypubs'.
    r"(?:[^/]+\.)?disqus\.com/.*",
    r"federation\.eams\.army\.mil/.*",
    r"www\.instagram\.com/.*",
    # A show's, an episode's or a track's player: only these three are left out. Every other
    # embed stays a document: "embed/playlist/" lists the playlist's tracks (226 words of a
    # site's own playlist in trueprepper), which is text.
    r"open\.spotify\.com/embed/(?:show|episode|track)/.*",
    r"trinket\.io/embed/.*",  # "This Trinket is no longer available"
    r"[^/]+\.cloudflarestream\.com/[^/]+/iframe.*",
    r"iframe\.videodelivery\.net/.*",
    r"announcekit\.(?:app|co)/.*",  # a "what's new" widget's POST captures: 276 empty pages of thalesdoc
    r"js\.driftt\.com/.*",  # "Drift Widget", a chat frame: 158 more
    # Random's own list named these two until this trawl (``zimread.NOT_A_PAGE``, a search of the
    # path); as full matches they name no document of today's Refinery that the rule did not name.
    r"[a-z0-9.-]+\.[a-z]{2,}/cdn-cgi/.*",  # Cloudflare's challenge and e-mail-protection pages
    r"[^?]+/oembed\?.*",  # an oEmbed answer (it has a query); a page about oEmbed has none
    # Print copies of articles held beside them: gotquestions' 10,362 (of 21,482 documents; the copy
    # was hit 1 and the article hit 2). Everything on that host is left out but the three ids
    # below: in the 2026-07 archive they are not copies and stay documents (verification of 2026-11-14,
    # every print page compared with every article): 71530 has no article beside it, and 228 and
    # 1779 keep short answers their article (now a list of links) no longer has. A new archive
    # wants that comparison again.
    # NOT here: armypubs' "Details_Printer.aspx" (17,383). Each has its "Details.aspx", but that
    # page's text stops at "View More Details +", and the print page alone holds what a
    # publication superseded, its distribution restriction, its PIN and its list of changes.
    r"printer\.gotquestions\.net/(?!GeneratePF\?articleId=(?:228|1779|71530)$).*",
    # A site's own listings: tag archives at its root (WordPress, Ghost: cheatography's 10,230), its
    # search results ("You searched for Malhar"), and a directory index sorted another way (Apache's
    # "?C=N;O=D": 37,312 of mutopia's pages; the index itself stays).
    # The Stacks Project keeps every result at "stacks.math.columbia.edu/tag/<tag>" (21,207
    # documents): today's archive stores them without the final slash and they do not match, and
    # the host is named here so that a crawl which stores them with one cannot lose them.
    r"(?!(?:www\.)?stacks\.math\.columbia\.edu/)[a-z0-9.-]+\.[a-z]{2,}/tag/[^/]+/(?:page/\d+/)?",
    r"[a-z0-9.-]+\.[a-z]{2,}/(?:[a-z]{2}/)?(?:page/\d+/)?\?s=.*",  # at its root or a language's
    r"[^?]+/\?C=[NMSD];O=[AD]",
    # Not here, on purpose (review of plan B, P1): MediaWiki's "Category:", "Portal:", "File:",
    # "Talk:" and "Special:" (WikiVet, ProofWiki and Gentoo write articles on Category pages; the
    # others are content or matched nothing), and any rule by host alone ("not the book's main
    # host"): crawls span hosts on purpose, and DevDocs' "java.base/..." only looks like one.
)


# A crawler's capture of a bot check in place of the page it asked for: the FAS Military Medicine
# archive holds the Special Forces Medical Handbook's part 1 as an AWS WAF page ("JavaScript is
# disabled. In order to continue, we need to verify that you're not a robot."), and Random landed on
# it every other visit (2026-11-05 deep dive). It sits at the page's own address, so no path rule
# finds it; its text does. The text is in <noscript>, which a page's readable text leaves out, so the
# page itself is read. Only a small page with a short text counts: an article about CAPTCHAs is long.
BOT_WALL_MAX_BYTES = 64 * 1024  # the FAS capture is 5 KB with the replay scripts warc2zim adds
BOT_WALL_MAX_TEXT = 1500
BOT_WALL = re.compile(
    r"verify (?:that )?you(?:'re| are) (?:not a robot|(?:a )?human)"  # AWS WAF, Cloudflare Turnstile
    r"|checking (?:if the site connection is secure|your browser before accessing)"  # Cloudflare
    r"|needs to review the security of your connection before proceeding"  # Cloudflare
    r"|enable javascript and cookies to continue"  # Cloudflare
    r"|attention required! \| cloudflare"
    r"|please complete the security check to access"  # Cloudflare (older)
    r"|press (?:&|and) hold to confirm you are a human"  # PerimeterX
    r"|please enable js and disable any ad blocker",  # DataDome
    re.IGNORECASE,
)
# Words every check above holds, looked for in the raw bytes first: most small pages are not read further.
_BOT_WALL_HINT = re.compile(
    rb"robot|human|connection is secure|your browser|security|cookies to continue|ad blocker", re.IGNORECASE
)
_CODE = re.compile(rb"<(script|style|template)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(rb"<[^>]*>")


def is_bot_wall(text: str) -> bool:
    """Whether ``text`` (a page's words, its ``<noscript>`` and ``<title>`` included) is only a bot
    check or challenge: short, and saying so."""
    if len(text) > 8 * BOT_WALL_MAX_TEXT:  # not joined: a long text is no check
        return False
    t = " ".join(text.replace("\u2019", "'").split())
    return len(t) <= BOT_WALL_MAX_TEXT and BOT_WALL.search(t) is not None


def is_bot_wall_page(page: bytes) -> bool:
    """A web page a crawler captured that is only a bot check (:func:`is_bot_wall`), not the page it
    asked for: not content; the Kiwix refine leaves it out and Random draws again. A page over
    :data:`BOT_WALL_MAX_BYTES` is not read."""
    if len(page) > BOT_WALL_MAX_BYTES or _BOT_WALL_HINT.search(page) is None:
        return False
    words = _TAG.sub(b" ", _CODE.sub(b" ", page)).decode("utf-8", "replace")
    return is_bot_wall(htmllib.unescape(words))


def skip_paths(access: Mapping[str, object]) -> tuple[str, ...]:
    """The source's patterns (each a full match against an entry path inside its book)."""
    raw = access.get("skip_paths")
    if raw is None:
        return DEFAULT_SKIP_PATHS
    if isinstance(raw, str):
        return (raw,)
    if isinstance(raw, Sequence):
        return tuple(str(x) for x in raw)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    raise ValueError(f"skip_paths must be a list of regular expressions, not {type(raw).__name__}")


def skip_regex(patterns: Sequence[str]) -> str:
    """One regex (full match) for ``patterns``; raises :class:`re.error` on a bad one."""
    for p in patterns:
        re.compile(p)
    return "|".join(f"(?:{p})" for p in patterns)


def _str_list(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list | tuple):
        return tuple(str(x) for x in cast(Sequence[object], value))
    return (str(value),)


def prefixes_books(access: Mapping[str, object]) -> bool:
    """Whether a ZIM source's native ids are ``<book>/<entry path>`` (a bundle) and not the entry
    path alone (one book): ``access.prefix_books`` when the registry pins it, else the selector's
    shape (one name and no category or tag is one book). The Kiwix adapter names its documents by
    this very function (``wsp_adapters.kiwix.prefix_books``), so the rule and the ids cannot disagree."""
    pinned = access.get("prefix_books")
    if isinstance(pinned, bool):
        return pinned
    raw = access.get("selector")
    sel: Mapping[str, object] = cast(Mapping[str, object], raw) if isinstance(raw, Mapping) else {}
    names = _str_list(sel.get("name")) + _str_list(sel.get("names"))
    return not (len(names) == 1 and sel.get("category") is None and sel.get("tag") is None)


@lru_cache(maxsize=256)
def _compiled(regex: str) -> re.Pattern[str]:
    return re.compile(regex)


@dataclass(frozen=True, slots=True)
class JunkRule:
    """Which pages of one ZIM source are not documents. Plain data (it crosses to the refine's worker
    processes); the compiled pattern is shared per process."""

    regex: str  # one full-match regex of entry paths (:func:`skip_regex`)
    bundle: bool  # native ids are "<book>/<entry path>"

    @classmethod
    def of(cls, access: Mapping[str, object]) -> JunkRule:
        """The rule of a ZIM source with this registry ``access`` block."""
        return cls(skip_regex(skip_paths(access)), prefixes_books(access))

    def is_junk_path(self, path: str) -> bool:
        """``path`` is an entry path inside its book: what the refine reads, and what a ZIM draws."""
        return bool(self.regex) and _compiled(self.regex).fullmatch(path) is not None

    def is_junk(self, native_id: str) -> bool:
        """``native_id`` is a document's id within the source (the book name first, in a bundle)."""
        return self.is_junk_path(native_id.partition("/")[2] if self.bundle else native_id)


DEFAULT_RULE = JunkRule(skip_regex(DEFAULT_SKIP_PATHS), bundle=False)
"""The default patterns over an entry path, for a reader that has a ZIM and no registry entry (a
random entry drawn in a worker process). Everything else asks :func:`junk_rule`."""


def _access(spec: SourceSpec) -> Mapping[str, object]:
    raw = spec.raw.get("access")
    return cast(Mapping[str, object], raw) if isinstance(raw, Mapping) else {}


def junk_rule(spec: SourceSpec | None) -> JunkRule | None:
    """The rule of ``spec``, or ``None`` when it is no ZIM source: only there is a native id an entry
    path (a court's docket number or a PDF's name means something else, and is never matched)."""
    if spec is None or spec.adapter != ZIM_ADAPTER:
        return None
    return JunkRule.of(_access(spec))


class JunkRules:
    """The rule of every source, by document id: what the API, the Oracle and the embedder ask.

    ``source`` looks a source up in the registry (``None``: unknown). A rule is worked out once per
    source; an unknown source is asked again, so one the registry gains later is not let through
    for the life of the process."""

    def __init__(self, source: Callable[[str], SourceSpec | None]) -> None:
        self._source = source
        self._rules: dict[str, JunkRule | None] = {}

    @classmethod
    def of(cls, specs: Sequence[SourceSpec]) -> JunkRules:
        by_id = {s.id: s for s in specs}
        return cls(by_id.get)

    def rule(self, source_id: str) -> JunkRule | None:
        if source_id not in self._rules:
            spec = self._source(source_id)
            if spec is None:
                return None
            self._rules[source_id] = junk_rule(spec)
        return self._rules[source_id]

    def is_junk(self, doc_id: str) -> bool:
        """Whether ``doc_id`` (``wsp:<source>/<native id>``) is a page that is not a document."""
        source_id, _, native = doc_id.removeprefix("wsp:").partition("/")
        rule = self.rule(source_id)
        return rule is not None and rule.is_junk(native)


def rules_stamp(patterns: Sequence[str], recipe: int) -> str:
    """The name of the rule a source is refined under: ``r<recipe>-<digest of its patterns>``.

    ``recipe`` is the adapter's own number, raised whenever it writes something else for the same
    archive (a language, a title, a page left out by its text): a change of patterns or of recipe
    gives another stamp, and ``wsp index stale`` lists the sources sealed under a different one.
    A digest per source, not one number for the library: a source with its own ``skip_paths`` is not
    stale because the default changed, and the stamp is written for ZIM sources only (a bare number in
    every seal would call every collection stale that the rule never touches)."""
    body = json.dumps(list(patterns), ensure_ascii=False, separators=(",", ":"))
    return f"r{recipe}-{hashlib.blake2b(body.encode('utf-8'), digest_size=6).hexdigest()}"
