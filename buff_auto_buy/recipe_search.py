"""Round-robin BUFF pages and keep a verified incumbent as candidates expand."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from src.float_calculator import WearRanges

from .recipe_market import Goods, Material, Solution, solve_materials

NEAR_RADIUS = 0.06
BELOW, ABOVE = -1, 1


def normalized_wear(row: Material) -> float:
    skin = row.goods.skin
    return (row.listing.wear - skin.minimum) / (skin.maximum - skin.minimum)


@dataclass(frozen=True)
class ListingPage:
    goods: Goods
    lower: float
    upper: float
    side: int
    distance: float
    near: bool
    price_hint: int
    number: int = 1

    def next(self, materials: Sequence[Material]) -> ListingPage:
        frontier = max((row.listing.price_cents for row in materials), default=self.price_hint)
        return replace(self, number=self.number + 1, price_hint=frontier)


def listing_pages(goods: Iterable[Goods], center: float) -> dict[str, list[ListingPage]]:
    """Partition each exterior into nearby and wider ranges on each side of the center."""
    pages: dict[str, list[ListingPage]] = defaultdict(list)
    for item in goods:
        width = item.skin.maximum - item.skin.minimum
        if width <= 0:
            continue
        raw_center = item.skin.minimum + width * center
        radius = width * NEAR_RADIUS
        ranges = (
            (item.lower, raw_center - radius, BELOW, False),
            (raw_center - radius, raw_center, BELOW, True),
            (raw_center, raw_center + radius, ABOVE, True),
            (raw_center + radius, item.upper, ABOVE, False),
        )
        for lower, upper, side, near in ranges:
            lower, upper = max(item.lower, lower), min(item.upper, upper)
            if round(lower, 9) < round(upper, 9):
                distance = min(abs(lower - raw_center), abs(upper - raw_center)) / width
                pages[item.skin.id].append(ListingPage(item, lower, upper, side, distance, near, item.floor_cents))
    return dict(pages)


def next_round(pages: Mapping[str, list[ListingPage]], round_number: int, center: float,
               candidates: Iterable[Material], first_sides: Mapping[str, int]) -> list[ListingPage]:
    """Take at most one outstanding page per skin in each pass."""
    active = {skin: options for skin, options in pages.items() if options}
    if round_number < 2:
        def nearest(page: ListingPage) -> tuple:
            return (not page.near, page.distance, page.price_hint, page.number, page.goods.id)

        ordered = sorted(active, key=lambda skin: (min(map(nearest, active[skin])), skin))
        plan = []
        for number, skin in enumerate(ordered):
            preferred = -first_sides[skin] if skin in first_sides else BELOW if number % 2 == 0 else ABOVE
            plan.append(min(active[skin], key=lambda page: (page.side != preferred, *nearest(page))))
        return plan

    unique = {row.asset_id: row for row in candidates}
    below = sum(normalized_wear(row) < center for row in unique.values())
    above = len(unique) - below
    # Once one side is materially thinner, a near page there is more useful than
    # another cheap page that points the same way as most of the existing pool.
    thin = BELOW if below * 3 < above * 2 else ABOVE if above * 3 < below * 2 else 0

    def priority(page: ListingPage) -> tuple:
        return (bool(thin and page.side != thin), bool(thin and not page.near), page.price_hint,
                page.distance, page.number, page.goods.id)

    return sorted((min(options, key=priority) for options in active.values()), key=priority)


def solution_is_current(solution: Solution, candidates: Mapping[str, Material], fixed_count: int) -> bool:
    return bool(solution.materials) and all(candidates.get(row.listing.order_id) == row
                                            for row in solution.materials[fixed_count:])


def refine_solution(candidates: Mapping[str, Material], previous: Solution, lower: float, upper: float,
                    ranges: WearRanges, fixed: Sequence[Material], stopped: Callable[[], bool]) -> Solution:
    """Use the cheapest still-current combination as the price bound for the next pass."""
    prior_rows = previous.materials[len(fixed):]
    seed = solution_is_current(previous, candidates, len(fixed))
    price_limit = sum(row.listing.price_cents for row in prior_rows) - 1 if seed else None
    solution = solve_materials(tuple(candidates.values()), lower, upper, ranges, fixed=fixed,
                               stopped=stopped, price_limit=price_limit)
    if seed and not solution.materials:
        return Solution(previous.materials, previous.wear, solution.optimal)
    return solution
