"""Check both roles against collection membership, independently of cached outcome IDs."""

from collections import defaultdict

import pytest

from buff_auto_buy.recipe_service import search_recipe_targets
from src.live_special import validate_live_target
from src.skin_range_db import TRACKED, SkinRangeDatabase


@pytest.fixture(scope="module")
def database():
    return SkinRangeDatabase()


def eligible_ids(database, outputs):
    ids = set()
    for collection in database.collections:
        members = database.skins_for_ids(collection["skin_ids"])
        ranks = {s.rarity_rank for s in members if s.rarity_rank is not None}
        for skin in members:
            if skin.rarity_rank is not None and skin.rarity_rank + (-1 if outputs else 1) in ranks:
                ids.add(skin.id)
    return ids


@pytest.mark.parametrize("outputs", [True, False])
def test_all_tradeup_searches(database, outputs):
    eligible = eligible_ids(database, outputs)
    assert eligible
    queries = defaultdict(set)
    for skin in database.skins:
        if skin.id not in eligible:
            continue
        weapon, finish = skin.name.split(" | ", 1)
        for variant in (["普通", TRACKED] if skin.stattrak else ["普通"]):
            name = skin.display_name(variant)
            marker = " (StatTrak™)" if variant == TRACKED else ""
            for query in (name, finish, weapon, f"{weapon}{marker}｜{finish} (久经沙场)"):
                queries[query].add((skin.id, variant))
    for query, expected in queries.items():
        rows = database.contract_suggestions(query, outputs=outputs)
        actual = {(row["id"], row["variant"]) for row in rows}
        assert expected <= actual, (query, expected - actual)
        assert all(sid in eligible for sid, _ in actual), query
        if outputs:
            assert set(search_recipe_targets(database, query)) == {row["name"] for row in rows}, query


def test_elite_build_is_an_output_for_awp_but_material_only_for_ak_and_p90(database):
    assert search_recipe_targets(database, "精英之作") == ["AWP | 精英之作", "StatTrak™ AWP | 精英之作"]
    hint = database.contract_hint("精英之作", outputs=True)
    assert "AK-47 | 精英之作" in hint and "P90 | 精英之作" in hint and "AWP" not in hint
    for weapon in ("AK-47", "P90"):
        query = f"{weapon} | 精英之作"
        assert not search_recipe_targets(database, query)
        assert database.contract_suggestions(query, outputs=False)[0]["name"] == query
        with pytest.raises(ValueError, match="只能用作"):
            validate_live_target(database, target_skin_value=query, target_float_value="0.2",
                                 precision_value="0.0001")


@pytest.mark.parametrize(("query", "name"), [
    ("ＡＷＰ｜精英之作", "AWP | 精英之作"),
    ("AK‑47（StatTrak™）｜红线", "StatTrak™ AK-47 | 红线"),
    ("USP-S 印花集", "USP消音版 | 印花集"),
    ("m4a1-s | 印花集", "M4A1消音版 | 印花集"),
    ("沙鹰印花集", "沙漠之鹰 | 印花集"),
])
def test_aliases_and_pasted_punctuation(database, query, name):
    assert search_recipe_targets(database, query)[0] == name
    assert database.require_skin(query).id == database.require_skin(name).id


def test_broad_search_honors_only_explicit_limits(database):
    names = search_recipe_targets(database, "AK47")
    assert len(names) > 16
    assert search_recipe_targets(database, "AK47", 12) == names[:12]
    assert database.skin("精英之作") is None
    assert len(search_recipe_targets(database, "格洛克18型 | 伽玛多普勒")) == 1


@pytest.mark.parametrize(("query", "expected"), [
    ("暗金 沙鹰 印花集", "StatTrak™ 沙漠之鹰 | 印花集"),
    ("暗金AK-47｜红线", "StatTrak™ AK-47 | 红线"),
    ("ＳＴ　ＡＫ－４７｜红线（久经沙场）", "StatTrak™ AK-47 | 红线"),
    ("暗金\u200bDeagle轻轨", "StatTrak™ 沙漠之鹰 | 轻轨"),
    ("暗金 M4A1S 印花集", "StatTrak™ M4A1消音版 | 印花集"),
    ("USPS（计数器）｜印花集", "StatTrak™ USP消音版 | 印花集"),
])
def test_tracked_aliases_resolve_to_the_same_skin(database, query, expected):
    assert search_recipe_targets(database, query) == [expected]
    assert database.require_skin(query) == database.require_skin(expected)
    assert database.require(query) == database.require(expected)
    for outputs in (True, False):
        results = database.contract_suggestions(query, outputs=outputs)
        eligible = outputs or database.require_skin(expected).can_trade_up
        assert [r["name"] for r in results] == ([expected] if eligible else [])


def test_alias_after_finish_and_excluded_variants(database):
    assert search_recipe_targets(database, "印花集 暗金 沙鹰") == ["StatTrak™ 沙漠之鹰 | 印花集"]
    assert not search_recipe_targets(database, "暗金 M4A4 主机")
    assert "没有 StatTrak" in database.contract_hint("暗金 M4A4 主机", outputs=True)
    for query in ("暗金 沙鹰 印花集", "印花集 暗金 沙鹰"):
        assert "不能作为" in database.contract_hint(query, outputs=False)
    with pytest.raises(ValueError, match="不能同时选择"):
        search_recipe_targets(database, "暗金 纪念品 红线")


def test_catalog_filters_before_limiting_and_labels_stattrak(database):
    from src.web_server import WebApplication

    app = WebApplication.__new__(WebApplication)
    app.database = database
    assert not app.search_skins("暗金 M4A4 主机", 10)["items"]
    rows = app.search_skins("暗金 沙鹰｜印花集", 10)["items"]
    assert [r["name"] for r in rows] == ["StatTrak™ 沙漠之鹰 | 印花集"]
    assert app.search_skins("沙鹰 印花集", 1)["items"][0]["name"] == "沙漠之鹰 | 印花集"
    expected = [s.id for s in database.search_skins("AK47", limit=None) if s.stattrak]
    assert [s.id for s in database.search_skins("暗金AK47", limit=12)] == expected[:12]
