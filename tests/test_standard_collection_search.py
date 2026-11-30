import pytest

from src.float_calculator import calculate_output_float, parse_wear_ranges
from src.live_special import NoMatchingCombination, search_live
from src.skin_range_db import SkinRangeDatabase
from src.tradeup import resolve_inputs


@pytest.mark.parametrize("collection_id, other_id", [
    ("collection-set-timed-drops-achroma", "collection-set-timed-drops-cool"),
    ("collection-set-timed-drops-cool", "collection-set-timed-drops-achroma"),
])
def test_special_search_uses_standard_outcome_relationship(collection_id, other_id):
    database = SkinRangeDatabase()
    own = next(skin for skin in database.skins if skin.can_trade_up and skin.rarity_rank == 0
               and collection_id in skin.collection_ids)
    other = next(skin for skin in database.skins if skin.can_trade_up and skin.rarity_rank == 0
                 and other_id in skin.collection_ids)
    target = next(database.require_skin(skin_id) for skin_id in own.outcome_ids
                  if collection_id in database.require_skin(skin_id).collection_ids)
    inventory = resolve_inputs([
        {"name": skin.name, "wear": repr(skin.minimum + 0.2 * (skin.maximum - skin.minimum)),
         "asset_id": str(1000 + index)}
        for index, skin in enumerate([own] * 10 + [other] * 5)
    ], database)
    ranges = parse_wear_ranges(0, 1, target.minimum, target.maximum)
    bound = calculate_output_float([item.item for item in inventory[:10]], ranges) - 1e-7
    settings = {"target_skin_value": target.id, "target_float_value": repr(bound), "precision_value": "0.000001"}
    with pytest.raises(NoMatchingCombination, match="只有 5 件"):
        search_live(inventory[5:], database, **settings)
    result = search_live(inventory, database, **settings)
    assert result["included_count"] == 10
    assert result["group_count"] == 1
    assert {item["name"] for item in result["groups"][0]["items"]} == {own.name}
