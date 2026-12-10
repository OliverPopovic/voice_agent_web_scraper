import pytest

from app.services.urls import (
    CrawlScope,
    UrlRejected,
    approve_source_url,
    is_public_address,
    normalize_excluded_paths,
    normalize_url,
    path_is_under,
    start_path_prefix,
)

ALLOWED = {"clinic.fixture.test"}


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("HTTP://Clinic.Fixture.Test:80/hours#central", "http://clinic.fixture.test/hours"),
        ("https://clinic.fixture.test:443", "https://clinic.fixture.test/"),
        ("http://clinic.fixture.test/services?utm_source=news&utm_medium=email", "http://clinic.fixture.test/services"),
        ("http://clinic.fixture.test/search?q=hours&gclid=abc&page=2", "http://clinic.fixture.test/search?page=2&q=hours"),
        ("http://clinic.fixture.test/a/./b/../c", "http://clinic.fixture.test/a/c"),
        ("http://clinic.fixture.test/services/", "http://clinic.fixture.test/services/"),
        ("http://clinic.fixture.test.:8080/x", "http://clinic.fixture.test:8080/x"),
    ],
)
def test_normalize_url(raw, expected):
    assert normalize_url(raw) == expected


def test_relative_links_resolve_against_base():
    base = "http://clinic.fixture.test/branches/central"
    assert normalize_url("riverside", base=base) == "http://clinic.fixture.test/branches/riverside"
    assert normalize_url("/hours", base=base) == "http://clinic.fixture.test/hours"
    assert normalize_url("../faq", base=base) == "http://clinic.fixture.test/faq"


@pytest.mark.parametrize(
    "raw,code",
    [
        ("ftp://clinic.fixture.test/file", "UNSUPPORTED_SCHEME"),
        ("javascript:alert(1)", "UNSUPPORTED_SCHEME"),
        ("mailto:reception@clinic.fixture.test", "UNSUPPORTED_SCHEME"),
        ("http://user:pass@clinic.fixture.test/", "CREDENTIALS_IN_URL"),
        ("http://user@clinic.fixture.test/", "CREDENTIALS_IN_URL"),
        ("", "INVALID_URL"),
    ],
)
def test_normalize_rejects(raw, code):
    with pytest.raises(UrlRejected) as info:
        normalize_url(raw)
    assert info.value.code == code


@pytest.mark.parametrize(
    "raw,code",
    [
        ("http://clinic.fixture.test.evil.example/", "HOST_NOT_APPROVED"),  # lookalike suffix
        ("http://evilclinic.fixture.test/", "HOST_NOT_APPROVED"),
        ("http://www.clinic.fixture.test/", "HOST_NOT_APPROVED"),  # subdomains are not implied
        ("http://10.250.37.10/", "IP_LITERAL_NOT_ALLOWED"),
        ("http://[::1]/", "IP_LITERAL_NOT_ALLOWED"),
        ("http://169.254.169.254/latest/meta-data/", "IP_LITERAL_NOT_ALLOWED"),
        ("http://clinic.fixture.test:8081/", "NONSTANDARD_PORT"),
    ],
)
def test_approve_source_url_rejects(raw, code):
    with pytest.raises(UrlRejected) as info:
        approve_source_url(raw, ALLOWED)
    assert info.value.code == code


def test_approve_requires_an_allowlist():
    with pytest.raises(UrlRejected) as info:
        approve_source_url("http://clinic.fixture.test/", set())
    assert info.value.code == "NO_APPROVED_HOSTS"


@pytest.mark.parametrize("raw", ["https://combis.hr/", "https://www.example.org/about", "http://sub.domain.co.uk"])
def test_any_public_host_mode_accepts_public_names(raw):
    approved = approve_source_url(raw, set(), allow_any_public_host=True)
    assert approved.hostname == normalize_url(raw).split("/")[2]


@pytest.mark.parametrize(
    "raw,code",
    [
        ("http://localhost/", "INTERNAL_HOST"),
        ("http://db/", "INTERNAL_HOST"),
        ("http://egress-proxy:4750/", "NONSTANDARD_PORT"),
        ("http://printer.local/", "INTERNAL_HOST"),
        ("http://metadata.google.internal/", "INTERNAL_HOST"),
        ("http://169.254.169.254/", "IP_LITERAL_NOT_ALLOWED"),
        ("http://10.0.0.5/", "IP_LITERAL_NOT_ALLOWED"),
        ("http://user:pw@example.org/", "CREDENTIALS_IN_URL"),
    ],
)
def test_any_public_host_mode_still_rejects_internal_targets(raw, code):
    with pytest.raises(UrlRejected) as info:
        approve_source_url(raw, set(), allow_any_public_host=True)
    assert info.value.code == code


def test_approve_accepts_exact_host():
    approved = approve_source_url(" http://Clinic.Fixture.Test/#top ", ALLOWED)
    assert approved.normalized_url == "http://clinic.fixture.test/"
    assert approved.hostname == "clinic.fixture.test"


@pytest.mark.parametrize(
    "address,public",
    [
        ("8.8.8.8", True),
        ("10.0.0.1", False),
        ("172.16.5.4", False),
        ("192.168.1.1", False),
        ("127.0.0.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("0.0.0.0", False),
        ("224.0.0.1", False),
        ("::1", False),
        ("fe80::1", False),
        ("fc00::1", False),
        ("::ffff:10.0.0.1", False),
        ("::ffff:8.8.8.8", True),
        ("2001:4860:4860::8888", True),
        ("not-an-ip", False),
    ],
)
def test_is_public_address(address, public):
    assert is_public_address(address) is public


def make_scope(**kwargs):
    defaults = dict(
        seed_url="http://clinic.fixture.test/",
        hostname="clinic.fixture.test",
        scope="site",
        excluded_paths=normalize_excluded_paths(["blog", "/private/", ""]),
        query_variant_cap=2,
    )
    defaults.update(kwargs)
    return CrawlScope(**defaults)


def test_scope_classification():
    scope = make_scope()
    assert scope.classify("http://clinic.fixture.test/hours") == ("crawl", None)
    assert scope.classify("http://other.example/") == ("out_of_scope", "OFF_HOST")
    assert scope.classify("https://clinic.fixture.test.evil.example/") == ("out_of_scope", "OFF_HOST")
    assert scope.classify("http://clinic.fixture.test:8081/") == ("out_of_scope", "OFF_HOST")
    assert scope.classify("http://clinic.fixture.test/blog/") == ("skip", "EXCLUDED_PATH")
    assert scope.classify("http://clinic.fixture.test/blog") == ("skip", "EXCLUDED_PATH")
    assert scope.classify("http://clinic.fixture.test/blogroll") == ("crawl", None)  # prefix is path-segment aware
    assert scope.classify("http://clinic.fixture.test/private/staff") == ("skip", "EXCLUDED_PATH")
    assert scope.classify("http://clinic.fixture.test/files/price-list.PDF") == ("skip", "UNSUPPORTED_TYPE")


def test_query_variant_cap_stops_parameter_traps():
    scope = make_scope()
    assert scope.classify("http://clinic.fixture.test/news?page=1")[0] == "crawl"
    assert scope.classify("http://clinic.fixture.test/news?page=2")[0] == "crawl"
    assert scope.classify("http://clinic.fixture.test/news?page=1")[0] == "crawl"  # already admitted
    assert scope.classify("http://clinic.fixture.test/news?page=3") == ("skip", "QUERY_VARIANT_CAP")
    assert scope.classify("http://clinic.fixture.test/news") == ("crawl", None)  # no query is not a variant


@pytest.mark.parametrize(
    ("url", "prefix"),
    [
        ("https://split.hr/kalendar", "/kalendar"),
        ("https://split.hr/kalendar/", "/kalendar"),
        ("https://split.hr/hr/kalendar/dogadanja", "/hr/kalendar/dogadanja"),
        ("https://example.test/events/index.html", "/events"),
        ("https://example.test/page.aspx?id=3", ""),
        ("https://example.test/", ""),
        ("https://example.test", ""),
    ],
)
def test_start_path_prefix(url, prefix):
    assert start_path_prefix(url) == prefix


def test_path_is_under_matches_whole_segments():
    assert path_is_under("/kalendar", "/kalendar")
    assert path_is_under("/kalendar/", "/kalendar")
    assert path_is_under("/kalendar/2026/advent", "/kalendar")
    assert not path_is_under("/kalendarium", "/kalendar")
    assert not path_is_under("/", "/kalendar")
    assert not path_is_under("/vijesti/kalendar", "/kalendar")
    assert path_is_under("/anything", "")


def test_scope_with_start_path_keeps_links_under_it():
    scope = CrawlScope(
        seed_url="https://split.hr/kalendar", hostname="split.hr", scope="site",
        excluded_paths=["/kalendar/arhiva"], path_prefix="/kalendar",
    )
    assert scope.classify("https://split.hr/kalendar/dogadjaj-1") == ("crawl", None)
    assert scope.classify("https://split.hr/kalendar?page=2") == ("crawl", None)
    assert scope.classify("https://split.hr/") == ("out_of_scope", "OUTSIDE_START_PATH")
    assert scope.classify("https://split.hr/vijesti/x") == ("out_of_scope", "OUTSIDE_START_PATH")
    assert scope.classify("https://split.hr/kalendar/arhiva/x") == ("skip", "EXCLUDED_PATH")
    assert scope.classify("https://other.example/kalendar") == ("out_of_scope", "OFF_HOST")
