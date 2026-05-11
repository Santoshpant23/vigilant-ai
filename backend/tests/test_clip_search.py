"""Tests for services/clip_search.py — query expansion + defensive match."""
from __future__ import annotations

from services.clip_search import _expand_query, QUERY_EXPANSIONS


class TestExpandQuery:
    def test_unknown_query_returns_itself(self):
        out = _expand_query("xyzzy unknown phrase")
        assert out == ["xyzzy unknown phrase"]

    def test_known_query_adds_synonyms(self):
        out = _expand_query("shoplifting")
        # Original is always first.
        assert out[0] == "shoplifting"
        # Some known synonyms are in the expansion.
        assert "stealing" in out
        assert "theft" in out

    def test_substring_match_triggers_expansion(self):
        # "person fighting" contains "fighting" -> should pick up the fight bucket
        out = _expand_query("person fighting")
        assert "physical altercation" in out

    def test_deduplicates_preserve_order(self):
        out = _expand_query("theft")
        assert len(out) == len(set(out))


class TestQueryExpansionsCoverage:
    def test_violence_terms_have_expansions(self):
        for term in ("fighting", "violence", "assault"):
            assert term in QUERY_EXPANSIONS

    def test_medical_terms_have_expansions(self):
        assert "medical" in QUERY_EXPANSIONS
        assert "fallen" in QUERY_EXPANSIONS["medical"] or "fallen" in QUERY_EXPANSIONS["falling"]
