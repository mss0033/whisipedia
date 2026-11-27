import re

import pytest

from wsp_core.listing import (
    BOT_WALL_MAX_BYTES,
    DEFAULT_RULE,
    DEFAULT_SKIP_PATHS,
    JunkRule,
    JunkRules,
    is_bot_wall,
    is_bot_wall_page,
    junk_rule,
    prefixes_books,
    rules_stamp,
    skip_paths,
    skip_regex,
)
from wsp_core.model import SourceSpec, SourceStatus, Tier

BOOK = JunkRule.of({"prefix_books": False})  # one book: a native id is the entry path
BUNDLE = JunkRule.of({"prefix_books": True})  # a bundle: "<book>/<entry path>"


def source(sid: str, adapter: str = "kiwix-opds", **access: object) -> SourceSpec:
    return SourceSpec(
        id=sid,
        name=sid,
        tier=Tier.T1,
        status=SourceStatus.ACTIVE,
        license="CC0-1.0",
        legal_basis="open-license",
        domain=("test",),
        adapter=adapter,
        raw={"id": sid, "access": {"adapter": adapter, **access}},
    )


@pytest.mark.parametrize(
    ("path", "listing"),
    [
        ("questions/tagged/first-aid", True),
        ("questions/tagged/first-aid_page=3", True),
        ("questions_page=10", True),
        ("users_page=3", True),
        ("questions/13068/first-aid-for-minor-burns", False),
        ("tags", False),
        ("A/Tagged_union", False),
    ],
)
def test_default_listing_paths(path: str, listing: bool) -> None:
    assert bool(re.fullmatch(skip_regex(DEFAULT_SKIP_PATHS), path)) is listing


def test_registry_overrides_and_bad_patterns() -> None:
    assert skip_paths({}) == DEFAULT_SKIP_PATHS
    assert skip_paths({"skip_paths": ["x/.*"]}) == ("x/.*",)
    assert skip_paths({"skip_paths": "x"}) == ("x",)
    with pytest.raises(re.error):
        skip_regex(["("])


def test_a_wiki_resource_page_is_never_a_document() -> None:
    """Appropedia's file pages under ``_assets_/`` hold only the wiki's menus (2026-10-16)."""
    assert BOOK.is_junk("_assets_/f8eae675/File:Main_board.pdf")
    assert BUNDLE.is_junk("appropedia_en_all/_assets_/f8eae675/File:Main_board.pdf")
    assert BOOK.is_junk("questions/tagged/first-aid")
    assert not BOOK.is_junk("Solar_cooker")
    assert not BOOK.is_junk("Notes_on_assets_/x")
    # third-party frames a web archive kept (2026-10-17 gap census)
    for frame in (
        "challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile/f/ov2/av0/rch/oyf0k/light/normal?lang=auto",
        "ghbtns.com/github-btn.html?user=less&repo=less.js&type=fork",
        "www.google.com/recaptcha/api2/anchor?ar=1&k=6Lce",
        "www.google.com/maps/embed?pb=!1m18",
        "youtube.fuzzy.replayweb.page/embed/aF5vI0NnSdA",
        "womenshistory.si.edu/media/oembed?url=https:/www.youtube.com/watch?v=6elfkbQQPew",
        "embed.spotify.com/?uri=spotify:track:2wd52lU3agY0P3x2hxPYhm",
    ):
        assert BOOK.is_junk(frame), frame
    assert BUNDLE.is_junk("lesscss.org_en_all/ghbtns.com/github-btn.html")
    assert not BOOK.is_junk("www.google.com/search/howsearchworks")
    assert not BOOK.is_junk("womenshistory.si.edu/media/oembed-guide")
    assert re.fullmatch(skip_regex(DEFAULT_SKIP_PATHS), "_assets_/f8/File:OS_policy.pdf")


@pytest.mark.parametrize(
    ("text", "wall"),
    [
        # FAS's Military Medicine archive, AWS WAF (2026-11-05 deep dive)
        (
            "JavaScript is disabled In order to continue, we need to verify that you\u2019re not a robot. "
            "This requires JavaScript. Enable JavaScript and then reload the page.",
            True,
        ),
        ("Just a moment... Checking if the site connection is secure. Ray ID: 8a1b", True),
        ("www.example.org needs to review the security of your connection before proceeding.", True),
        ("Verify you are human by completing the action below.", True),
        ("Press & Hold to confirm you are a human (and not a bot).", True),
        # an article about CAPTCHAs is long; a short page that does not ask is a page
        ("A CAPTCHA asks you to verify that you're not a robot. " + "History of the test. " * 120, False),
        ("Robots: a short glossary entry on industrial robots.", False),
        ("", False),
    ],
)
def test_bot_wall(text: str, wall: bool) -> None:
    assert is_bot_wall(text) is wall


FAS_CAPTURE = (
    b'<!DOCTYPE html><html><head><script>window.gokuProps = {"key": "AQID"};</script><title></title>'
    b'</head><body><div id="challenge-container"></div><script>AwsWafIntegration.getToken();</script>'
    b"<noscript><h1>JavaScript is disabled</h1>In order to continue, we need to verify that you&#039;re "
    b"not a robot. This requires JavaScript. Enable JavaScript and then reload the page.</noscript>"
    b"</body></html>"
)


def test_a_captured_bot_check_page() -> None:
    """The FAS capture's words are in <noscript>, which a page's readable text drops (2026-11-05 deep
    dive): the page itself is read, scripts and styles left out."""
    assert is_bot_wall_page(FAS_CAPTURE)
    cloudflare = b"<title>Just a moment...</title><style>p{}</style><p>Verify you are human by completing</p>"
    assert is_bot_wall_page(cloudflare)
    # The words in a script are not the page's: a page whose code mentions robots is a page.
    assert not is_bot_wall_page(b"<script>// verify that you're not a robot</script><p>Field dressing.</p>")
    assert not is_bot_wall_page(b"<p>Field dressing: apply pressure.</p>")
    big = FAS_CAPTURE.replace(b"</body>", b"<!--" + b"x" * BOT_WALL_MAX_BYTES + b"--></body>")
    assert not is_bot_wall_page(big)  # never read past the limit


def test_an_ifixit_user_profile_is_never_a_document() -> None:
    """2026-11-05 deep dive: all ten hits for "Albert Einstien" were iFixit user profiles."""
    assert BUNDLE.is_junk("ifixit_en_all/User/1554889/einstein")
    assert BOOK.is_junk("User/2932530/albert einstien")
    assert not BUNDLE.is_junk("ifixit_en_all/Guide/iPhone+6+Battery+Replacement/9581")
    assert not BUNDLE.is_junk("ifixit_en_all/Device/iPhone_6")
    assert not BOOK.is_junk("User:Jimbo_Wales")  # a MediaWiki user page is named with a colon
    assert not BUNDLE.is_junk("ifixit_en_all/User/1554889/einstein/extra")


# --- trawl 2026-11-10 (data-quality 01, 04, 13): the patterns measured in P1-dry-run.md ---------------


@pytest.mark.parametrize(
    "path",
    [
        # Stack Exchange (sotoki) user profiles: three in ten of the source's 46.9 M pages
        "users/12936469/hog-rider",
        "users/100/cheese",
        "users/29698",
        # third-party frames and login pages a crawl kept
        "disqus.com/embed/comments/?base=default&f=devhints&t_i=gnupg&t_u=https:/devhints.io/gnupg",
        "disqus.com/recommendations/?base=default&f=devhints",
        "federation.eams.army.mil/pool/sso/authenticate/l/15?f=c&m=GET&p=10275&r=f",
        "www.instagram.com/p/B-fYNaQhWVU/embed/captioned/?cr=1&v=14",
        "open.spotify.com/embed/show/0l3bSRlBcKInYYzIan2TI2?utm_source=generator",
        "open.spotify.com/embed/episode/5Xy1?utm_source=generator",
        "trinket.io/embed/music/026277e656",
        "customer-eq7kiuol0tk9chox.cloudflarestream.com/1dceeb7d0cf1f9b93a10a3c/iframe?poster=x",
        "iframe.videodelivery.net/386fc45c6b24d4a7b28d4e964c9a074d?poster=https:/x",
        "announcekit.app/widgets/v2/25unTO/view?__wb_method=POST&json-body={}",
        "js.driftt.com/core/chat?d=1&region=US",
        "www.cloudflare.com/cdn-cgi/l/email-protection",
        "womenshistory.si.edu/api/oembed?url=https:/x",
        # print copies whose article is held beside them, and the print host's error page
        "printer.gotquestions.net/GeneratePF?articleId=512",
        "printer.gotquestions.net/GeneratePF?articleId=2281",  # not one of the three kept below
        "printer.gotquestions.net/?status=404",
        # a site's tag listings, its own search results, a directory index sorted another way
        "ragajunglism.org/tag/s-s5/page/3/",
        "milneopentextbooks.org/tag/academic-writing/",
        "ragajunglism.org/page/7/?s=Malhar&id=33554&post_type=page",
        "www.encyclopedie-environnement.org/en/?s=rayonnement corps noir",
        "www.mutopiaproject.org/ftp/SorF/O6/sorf-op6n02/?C=N;O=A",
    ],
)
def test_pages_the_trawl_found_are_not_documents(path: str) -> None:
    assert BOOK.is_junk(path)
    assert BUNDLE.is_junk(f"some_book_en_all/{path}")


@pytest.mark.parametrize(
    "path",
    [
        "questions/13068/first-aid-for-minor-burns",
        "users",  # the list of users itself: untouched, as "tags" is
        "A/users/12/x",
        "www.gotquestions.org/grace-of-God.html",
        "armypubs.army.mil/ProductMaps/PubForm/Details.aspx?PUB_ID=101413",
        # the print page alone holds the superseded list, the restriction code and the changes
        "armypubs.army.mil/ProductMaps/PubForm/Details_Printer.aspx?PUB_ID=101413",
        # print pages that are no copy of an article held beside them (2026-07 archive)
        "printer.gotquestions.net/GeneratePF?articleId=71530",
        "printer.gotquestions.net/GeneratePF?articleId=228",
        "printer.gotquestions.net/GeneratePF?articleId=1779",
        "armypubs.army.mil/Errors/404.aspx?aspxerrorpath=/ProductMaps/PubForm/Details_Printer.aspx",
        "www.mutopiaproject.org/ftp/SorF/O6/sorf-op6n02/",  # the directory index itself stays
        "ragajunglism.org/ragas/malhar/",
        "html/tag/div/",  # a reference page about a tag: no host before it
        "docs.example.org/reference/html/tag/div/",  # nor is "tag" the site's first segment here
        "example.org/search?s=x",
        "open.spotify.com/track/7GGgQvI5O",
        "open.spotify.com/embed/playlist/6p7KnlLGb5UWnh4pOdXAt5?utm_source=oembed",  # lists its tracks
        "stacks.math.columbia.edu/tag/0000",  # a result of the Stacks Project, as the archive stores it
        "stacks.math.columbia.edu/tag/0000/",  # and as another crawl might
        "strawpoll.com/embed/polls/7rnzmxp1DyO",  # a poll's question and options: left a document
        "embed.reddit.com/r/selfhosted/comments/1bo9tdq/introducing_hoarder/",  # holds the post
        "example.org/notes-on-cdn-cgi/",
        "cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1",  # no host before it: not a crawl's
        "wiki/cdn-cgi/",
        "docs.joinmastodon.org/methods/oembed/",  # a page about oEmbed
        "API/oembed",
        "forum.example.org/viewtopic/?s=abc&t=5",  # "s" is not a search here: not at the site's root
        "example.org/oembed-guide",
        # MediaWiki namespaces are not in the default (review of plan B, P1 item 3): a Portal is
        # curated content, Talk holds explain xkcd's discussion, a File page describes an image, and
        # WikiVet, ProofWiki and Gentoo write their articles on Category pages (dry run 2026-11-14).
        "Portal:Panama",
        "Talk:1234:_Douglas_Engelbart_(1925-2013)",
        "File:Main_board.pdf",
        "Category:Nocardia_species",
        "Special:Search",
    ],
)
def test_pages_that_stay_documents(path: str) -> None:
    assert not BOOK.is_junk(path)
    assert not BUNDLE.is_junk(f"some_book_en_all/{path}")


def test_one_rule_for_a_bundle_a_single_site_and_a_wiki() -> None:
    """Review of plan B, P1 item 2: search and the embedder also tried an id with its first segment
    removed, for every source. In a single crawled site that segment is the host, so
    ``example.org/users/12/x`` was hidden from search for good while the refine, which matches the
    entry path, kept it. Now the first segment is a book only where the source prefixes books."""
    bundle = source("stackexchange", selector={"category": "stack_exchange"})
    site = source("kiwix-example-org", selector={"name": "example.org_en_all"})
    wiki = source("kiwix-wikem", selector={"name": "wikem_en_all"})
    pinned = source("kiwix-pinned", selector={"name": "one"}, prefix_books=True)
    court = source("courtlistener", adapter="courtlistener")
    rules = JunkRules.of([bundle, site, wiki, pinned, court])
    assert rules.is_junk("wsp:stackexchange/stackoverflow.com_en_all/users/12936469/hog-rider")
    assert not rules.is_junk("wsp:stackexchange/stackoverflow.com_en_all/questions/11227809/why")
    assert not rules.is_junk("wsp:stackexchange/users/12936469")  # a book named "users" has a page
    # a single site: the id is the entry path, host first; nothing is taken off
    assert not rules.is_junk("wsp:kiwix-example-org/example.org/users/12/x")
    assert not rules.is_junk("wsp:kiwix-example-org/example.org/questions/tagged/python")
    assert rules.is_junk("wsp:kiwix-example-org/disqus.com/embed/comments/?base=default")
    assert rules.is_junk("wsp:kiwix-example-org/example.org/tag/news/")
    # a wiki in one book
    assert not rules.is_junk("wsp:kiwix-wikem/Portal:Categories")
    assert not rules.is_junk("wsp:kiwix-wikem/Sepsis")
    assert rules.is_junk("wsp:kiwix-wikem/_assets_/f8/File:X.pdf")
    # prefix_books pinned in the registry wins over the selector's shape
    assert rules.is_junk("wsp:kiwix-pinned/one/users/5/x")
    assert not rules.is_junk("wsp:kiwix-pinned/users/5/x")
    # not a ZIM source, or not in the registry: its ids mean something else
    assert not rules.is_junk("wsp:courtlistener/users/5/x")
    assert not rules.is_junk("wsp:unknown/users/5/x")
    assert junk_rule(court) is None
    assert junk_rule(None) is None
    # what each consumer asks is the same object: the refine with an entry path, the rest with an id
    rule = junk_rule(bundle)
    assert rule is not None
    assert rule.bundle
    assert rule.is_junk_path("users/5/x")
    assert rule.is_junk("stackoverflow.com_en_all/users/5/x")
    assert DEFAULT_RULE.is_junk_path("users/5/x")
    assert not DEFAULT_RULE.bundle


def test_a_source_the_registry_gains_later_is_asked_again() -> None:
    known: dict[str, SourceSpec] = {}
    rules = JunkRules(known.get)
    assert not rules.is_junk("wsp:se/users/5/x")
    known["se"] = source("se", selector={"name": "se_en_all"})
    assert rules.is_junk("wsp:se/users/5/x")


def test_a_source_with_its_own_patterns() -> None:
    own = source("own", selector={"name": "x"}, skip_paths=["drafts/.*"])
    none = source("none", selector={"name": "x"}, skip_paths=[])
    rules = JunkRules.of([own, none])
    assert rules.is_junk("wsp:own/drafts/1")
    assert not rules.is_junk("wsp:own/users/5/x")
    assert not rules.is_junk("wsp:none/users/5/x")
    assert not rules.is_junk("wsp:none/")


@pytest.mark.parametrize(
    ("access", "bundle"),
    [
        ({"selector": {"name": "wikem_en_all"}}, False),
        ({"selector": {"names": ["wikem_en_all"]}}, False),
        ({"selector": {"names": ["a", "b"]}}, True),
        ({"selector": {"category": "stack_exchange"}}, True),
        ({"selector": {"name": "a", "tag": "devdocs"}}, True),
        ({"selector": {"name": "a"}, "prefix_books": True}, True),
        ({"selector": {"category": "x"}, "prefix_books": False}, False),
        ({}, True),
    ],
)
def test_which_sources_prefix_books(access: dict[str, object], bundle: bool) -> None:
    assert prefixes_books(access) is bundle


def test_the_rules_stamp_names_the_patterns_and_the_recipe() -> None:
    """Review of plan B, P1 item 7: a digest of the source's own patterns and the adapter's recipe
    number, so a later adapter change (P3) makes every source refined before it stale."""
    default = rules_stamp(DEFAULT_SKIP_PATHS, 1)
    assert re.fullmatch(r"r1-[0-9a-f]{12}", default)
    assert rules_stamp(list(DEFAULT_SKIP_PATHS), 1) == default
    assert rules_stamp(DEFAULT_SKIP_PATHS, 2) != default
    assert rules_stamp(DEFAULT_SKIP_PATHS, 2).startswith("r2-")
    assert rules_stamp((*DEFAULT_SKIP_PATHS, "x/.*"), 1) != default
    assert rules_stamp(("a", "b"), 1) != rules_stamp(("ab",), 1) != rules_stamp(("b", "a"), 1)
