"""Gatekeeper building blocks: text helpers, filing categories, entity linking, alias builder, config."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.config import load_config
from app.gatekeeper import aliases as ab
from app.gatekeeper.categories import CategoryMap, normalize_category
from app.gatekeeper.credibility import Credibility, best_tier
from app.gatekeeper.engine import NearDupWindow
from app.gatekeeper.entities import AliasIndex, EntityLinker, MacroTagger, is_english
from app.gatekeeper.text import canonical_url, embed_text, filing_subject, jaccard, shingles, url_hash
from tests.conftest import ROOT

UNIVERSE = {"RELIANCE", "SBIN", "BANKINDIA", "LT", "LTF", "INFY", "TMPV", "HINDUNILVR", "M&M", "TECHM"}
ALIASES = {
    "_ignore": ["Reliance Power", "Tata Sons"],
    "RELIANCE": ["Reliance Industries", "RIL", "Reliance"],
    "SBIN": ["State Bank of India", "SBI"],
    "BANKINDIA": ["Bank of India"],
    "LT": ["Larsen & Toubro", "L&T"],
    "LTF": ["L&T Finance"],
    "INFY": ["Infosys"],
    "TMPV": ["Tata Motors"],
    "HINDUNILVR": ["Hindustan Unilever", "HUL"],
    "M&M": ["Mahindra & Mahindra", "M&M"],
    "TECHM": ["Tech Mahindra"],
}


def linker(max_symbols: int = 3) -> EntityLinker:
    return EntityLinker(
        AliasIndex(ALIASES), MacroTagger(["RBI", "repo rate", "crude"]), ["policy"], max_symbols
    )


def link(headline: str, source_type: str = "news", symbol: str | None = None):
    return linker().link(headline=headline, source_type=source_type, symbol=symbol, universe=UNIVERSE)


# -- text --------------------------------------------------------------------------------------------------
def test_canonical_url_drops_tracking_and_normalizes():
    a = canonical_url("HTTP://www.Example.com/news/x/?utm_source=tw&id=5&fbclid=abc#top")
    assert a == "https://example.com/news/x?id=5"
    assert url_hash("https://example.com/news/x?id=5") == url_hash(
        "http://www.example.com/news/x/?id=5&utm_medium=a"
    )
    assert canonical_url(None) is None and canonical_url("not a url") is None


def test_shingle_jaccard_finds_syndicated_copies():
    a = shingles("Infosys Q2 profit rises 12%, beats estimates", 5)
    b = shingles("Infosys Q2 profit rises 12% beats estimates - Reuters", 5)
    c = shingles("Infosys wins $1.5 billion deal from European bank", 5)
    assert jaccard(a, b) >= 0.8 > jaccard(a, c)


def test_filing_subject_and_embed_text():
    body = "TAC Infosec Limited has informed the Exchange about General Updates |SUBJECT: General Updates"
    assert filing_subject(body) == "General Updates"
    assert filing_subject("no subject here") is None
    rss = "Welspun Corp Limited: Welspun Corp Limited has informed the Exchange about Order win - pipes"
    assert embed_text(rss, "Welspun Corp Limited", True) == "Welspun Corp Limited: Order win - pipes"
    assert embed_text("Infosys beats estimates", None, False) == "Infosys beats estimates"


# -- filing categories -------------------------------------------------------------------------------------
def test_category_normalization_and_lookup():
    assert normalize_category("Sale or disposal-XBRL") == normalize_category("Sale or disposal")
    assert normalize_category(
        "Update-Acquisition (including agreement to acquire)-XBRL"
    ) == normalize_category("Acquisition (including agreement to acquire)")
    assert normalize_category("Disruption of operations (Sub-para 6-Para B)") == "disruption of operations"
    m = CategoryMap({"mna": ["Acquisition"], "other": ["General Updates"], "routine": ["Trading Window"]})
    assert m.lookup("ACQUISITION-XBRL").event_type == "mna" and m.lookup("Acquisition").origin == "rule"
    assert m.lookup("General Updates").origin == "none"  # "other": the LLM decides
    assert m.lookup("Something new") is None and m.lookup(None) is None


def test_shipped_category_map_covers_recorded_rss_subjects():
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    m = CategoryMap(loaded.side_yaml("filing_categories.yaml"))
    for cat in ("Bagging/Receiving of orders/contracts (Sub-para 4-Para B)", "Outcome of Board Meeting-XBRL",
                "Trading Window-XBRL", "Credit Rating- New", "Bulk deal", "Financial Results"):  # fmt: skip
        assert m.lookup(cat) is not None, cat
    assert m.lookup("Bulk deal").event_type == "block_deal"


# -- entity linking ----------------------------------------------------------------------------------------
def test_longest_alias_wins_and_spans_are_not_reused():
    r = link("State Bank of India raises deposit rates")
    assert r.symbols == ("SBIN",) and r.method == "alias"  # not BANKINDIA
    assert link("L&T Finance Q3 profit jumps").symbols == ("LTF",)  # not LT
    assert link("Tech Mahindra and Mahindra & Mahindra sign pact").symbols == ("TECHM", "M&M")


def test_ignored_names_block_shorter_aliases():
    assert not link("Reliance Power shares hit upper circuit").linked
    assert link("Reliance shares rise as Reliance Power slides").symbols == ("RELIANCE",)


def test_acronyms_are_case_sensitive():
    assert link("RIL to raise Rs 10,000 crore").symbols == ("RELIANCE",)
    assert not link("Brazil's ril river floods").linked
    assert link("HUL price hike").symbols == ("HINDUNILVR",)
    assert link("Infosys's Q3 beat").symbols == ("INFY",)  # possessive still a whole word


def test_source_symbol_universe_macro_and_roundups():
    assert link("anything", "filing", symbol="INFY").method == "source"
    assert link("anything", "filing", symbol="KRN").method == "not_universe"
    assert link("RBI hikes repo rate", "policy").method == "macro_source"
    assert link("Crude jumps 3% on supply fears").method == "macro_keyword"
    assert not link("Crude jumps 3%", "filing").linked  # filings are never macro
    r = link("Stocks to watch: Infosys, RIL, SBI, HUL, Tata Motors")
    assert r.method == "roundup" and r.symbols == () and not r.macro
    assert not link("Cricket: India beat Australia").linked
    assert (
        link("\u0930\u093f\u091c\u0930\u094d\u0935 \u092c\u0948\u0902\u0915 RBI", "policy").method
        == "not_english"
    )
    assert is_english("Infosys Q2: \u20b9 7,100 crore profit") and not is_english("1234 -- !!")


def test_filing_without_symbol_links_only_its_filer():
    # 2026-12-17: "... listed on BSE Limited" linked another company's filing to BSE
    r = link("Laxmi Goldorna House Limited: Laxmi Goldorna House Limited has informed the Exchange that its "
             "shares are listed on State Bank of India Limited", "filing")  # fmt: skip
    assert r.method == "not_universe" and not r.linked
    r = link(
        "L&T Finance Limited: L&T Finance Limited has informed the Exchange about a loan from SBI", "filing"
    )
    assert r.symbols == ("LTF",)
    # news is still matched on the whole headline; a filing without a "Filer: " prefix too
    assert link("Infosys wins deal; SBI to fund it").symbols == ("INFY", "SBIN")
    assert link("Infosys board approves buyback", "filing").symbols == ("INFY",)


# -- near-duplicate window ---------------------------------------------------------------------------------
def test_near_dup_window_respects_time():
    t = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)
    w = NearDupWindow(5, timedelta(hours=24))
    w.add(t, 7, "Infosys Q2 profit rises 12%, beats estimates")
    assert w.best("Infosys Q2 profit rises 12% beats estimates", t + timedelta(hours=1))[0] == 7
    assert w.best("Infosys Q2 profit rises 12% beats estimates", t - timedelta(minutes=1)) is None  # future
    assert w.best("Infosys Q2 profit rises 12% beats estimates", t + timedelta(hours=25)) is None
    assert len(w) == 0  # pruned


# -- credibility -------------------------------------------------------------------------------------------
def test_credibility_weights_and_tiers(cfg):
    c = Credibility(cfg.credibility)
    assert c.weight("filing", "NSE") == 1.0 and c.weight("news", "Reuters") == 0.9
    assert c.weight("news", "Mint") == 0.75 and c.weight("news", "CNBC") == 0.6
    assert c.tier("news", "Reuters") == "wire" and c.tier("policy", "RBI") == "exchange"
    assert best_tier(["media", "wire", "exchange"]) == "exchange"


# -- alias builder -----------------------------------------------------------------------------------------
def test_alias_variants():
    assert ab.variants("Maruti Suzuki India Limited") == ["Maruti Suzuki India", "Maruti Suzuki"]
    assert ab.variants("State Bank of India") == ["State Bank of India", "State Bank"]
    assert ab.variants("Coal India Limited") == ["Coal India"]  # "Coal" alone is not an alias
    assert ab.variants("APOLLO HOSPITALS ENTER. L", truncated=True) == ["Apollo Hospitals"]
    assert ab.variants("BHARAT PETROLEUM CORP  LT", truncated=True) == [
        "Bharat Petroleum Corp",
        "Bharat Petroleum",
    ]


def test_alias_merge_keeps_hand_edits():
    merged = ab.merge({"_ignore": ["Reliance Power"], "RELIANCE": ["RIL"]},
                      {"RELIANCE": ["Reliance Industries", "ril"], "INFY": ["Infosys"]})  # fmt: skip
    assert list(merged) == ["_ignore", "INFY", "RELIANCE"]
    assert merged["RELIANCE"] == ["RIL", "Reliance Industries"]


# -- config ------------------------------------------------------------------------------------------------
def test_side_files_are_part_of_the_config_version(tmp_path):
    main = (ROOT / "config" / "tradepilot.yaml").read_text(encoding="utf-8")
    (tmp_path / "tradepilot.yaml").write_text(main, encoding="utf-8")
    v0 = load_config(tmp_path / "tradepilot.yaml").version
    (tmp_path / "aliases.yaml").write_text("INFY: [Infosys]\n", encoding="utf-8")
    v1 = load_config(tmp_path / "tradepilot.yaml")
    assert v1.version != v0 and v1.side_yaml("aliases.yaml") == {"INFY": ["Infosys"]}
    assert "# --- file: aliases.yaml" in v1.text


def test_shipped_alias_file_parses():
    loaded = load_config(ROOT / "config" / "tradepilot.yaml")
    idx = AliasIndex(loaded.side_yaml("aliases.yaml"))
    assert len(idx.symbols) >= 200
    assert [s for s, _ in idx.match("Reliance Power and Tata Sons news; L&T Finance up")] == ["LTF"]


async def test_mapped_categories_leave_the_unmapped_count():
    from types import SimpleNamespace

    from app.gatekeeper.categories import CategoryMap
    from app.gatekeeper.engine import UNMAPPED_KEY, Gatekeeper

    class R:
        h = {UNMAPPED_KEY: {"Dividend": "1", "Something new": "2"}}

        async def hkeys(self, k):
            return list(self.h[k])

        async def hdel(self, k, *fields):
            for f in fields:
                self.h[k].pop(f, None)

    r = R()
    gk = SimpleNamespace(_redis=r, _categories=CategoryMap({"other": ["Dividend"]}))
    await Gatekeeper.forget_mapped_categories(gk)
    assert r.h[UNMAPPED_KEY] == {"Something new": "2"}
