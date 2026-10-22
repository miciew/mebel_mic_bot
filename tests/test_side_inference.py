"""Shape inference by side count and canonical ordering of unnamed sides."""
import unittest
from unittest.mock import patch

from services import conversation, query_parser, search
from services.dimensions import extract_dimension_values, parse_dimension_constraints
from services.formatter import format_search_summary
import test_corner_pairs as corner_tests


class SideInferenceTests(unittest.TestCase):
    setUp = corner_tests.CornerPairTests.setUp
    assert_results = corner_tests.CornerPairTests.assert_results

    def append_product(self, identifier, size, subcategory="Угловой"):
        product = self.catalog.iloc[0].to_dict()
        product.update(ID=identifier, Размер=size, Подкатегория=subcategory)
        self.catalog.loc[len(self.catalog)] = product

    def test_one_size_selects_straight_and_excludes_other_subcategories(self):
        self.append_product("folding", "270x90", "Раскладной")
        query = query_parser.parse_query("кухня 3 метра")
        self.assertNotIn("exclude_corner", query)
        self.assertEqual(query["sub_category"], "прямой")
        self.assert_results(query, ["straight"])

    def test_one_range_is_one_side_not_two_sizes(self):
        query = query_parser.parse_query("кухня от 2 до 3 метров")
        self.assertEqual(query["sub_category"], "прямой")
        self.assertEqual(query["min_length_cm"], 200)
        self.assertEqual(query["max_length_cm"], 300)
        self.assert_results(query, ["straight"])

    def test_one_dash_range_is_supported(self):
        for text in ("кухня 200–300 см", "кухня 200-300 см", "кухня 200—300 см"):
            query = query_parser.parse_query(text)
            self.assertEqual(query["sub_category"], "прямой")
            self.assertEqual(query["min_length_cm"], 200)
            self.assertEqual(query["max_length_cm"], 300)

    def test_single_side_filters_longer_catalog_axis_when_unnamed(self):
        self.append_product("too_long_straight", "100x400", "Прямой")
        self.assert_results(query_parser.parse_query("кухня до 3 метров"), ["straight"])

    def test_two_scalars_are_sorted_independently_of_order(self):
        for text in ("кухня 2 на 3 метра", "кухня 3 на 2 метра", "кухня 2 м и 3 м"):
            query = query_parser.parse_query(text)
            self.assertEqual(query["length_cm"], 300)
            self.assertEqual(query["width_cm"], 200)
            self.assertEqual(query["sub_category"], "угловой")
            self.assert_results(query, ["exact", "rotated"])

    def test_two_ranges_are_sorted_by_upper_bound(self):
        for text in ("кухня 180–200 см и 280–300 см", "кухня от 280 до 300 см и от 180 до 200 см"):
            query = query_parser.parse_query(text)
            self.assertEqual((query["min_length_cm"], query["max_length_cm"]), (280, 300))
            self.assertEqual((query["min_width_cm"], query["max_width_cm"]), (180, 200))
            self.assert_results(query, ["exact", "rotated", "smaller", "smaller_rotated"])

    def test_equal_upper_bounds_are_sorted_by_lower_bound(self):
        query = query_parser.parse_query("кухня от 180 до 300 см и от 200 до 300 см")
        self.assertEqual(query["min_length_cm"], 200)
        self.assertEqual(query["min_width_cm"], 180)

    def test_contained_ranges_compare_actual_longer_and_shorter_sides(self):
        self.append_product("nested_fail", "210x280")
        self.append_product("nested_fit", "280x300")
        query = query_parser.parse_query("кухня 250–300 см и 200–400 см")
        self.assertEqual((query["min_length_cm"], query["max_length_cm"]), (200, 400))
        self.assert_results(query, ["nested_fit"])

    def test_open_lower_ranges_are_sorted_by_lower_bound(self):
        query = query_parser.parse_query("кухня от 200 см и от 300 см")
        self.assertEqual(query["min_length_cm"], 300)
        self.assertEqual(query["min_width_cm"], 200)
        self.assert_results(query, ["exact", "rotated", "fraction"])

    def test_incomparable_open_ranges_require_axis_names(self):
        query = query_parser.parse_query("кухня от 200 см и до 300 см")
        self.assertEqual(query["dimension_issues"][0]["kind"], "axes")
        self.assertIsNone(query["sub_category"])

    def test_one_scalar_and_one_range_keep_scalar_exact(self):
        query = query_parser.parse_query("кухня 200 см и от 280 до 300 см")
        self.assertEqual(query["length_cm"], 0)
        self.assertEqual(query["width_cm"], 200)
        self.assert_results(query, ["exact", "rotated"])

    def test_named_side_order_overrides_relative_size(self):
        query = query_parser.parse_query("кухня длина от 180 до 200 см, ширина от 280 до 300 см")
        self.assertEqual(query["min_length_cm"], 180)
        self.assertEqual(query["min_width_cm"], 280)
        self.assertFalse(query["dimension_sides"]["unordered"])
        self.assert_results(query, ["exact", "smaller"])

    def test_named_single_width_is_not_changed_to_length(self):
        query = query_parser.parse_query("кухня ширина до 200 см")
        self.assertEqual(query["sub_category"], "прямой")
        self.assertEqual(query["max_width_cm"], 200)
        self.assertEqual(query["length_cm"], 0)

    def test_explicit_corner_has_priority_over_one_size(self):
        query = query_parser.parse_query("угловая кухня 3 метра")
        self.assertEqual(query["sub_category"], "угловой")
        self.assertNotIn("exclude_corner", query)
        self.assertNotIn("inferred_subcategory", query)
        for function in (search.filter_products, search.filter_for_question):
            self.assertNotIn("straight", function(self.catalog, query)["ID"].tolist())

    def test_explicit_noncorner_has_priority_over_two_ranges(self):
        query = query_parser.parse_query("прямая кухня 180–200 см и 280–300 см")
        self.assertEqual(query["sub_category"], "прямой")
        self.assertNotIn("corner_size_mode", query)
        self.assert_results(query, ["straight"])

    def test_height_only_does_not_count_as_a_floor_side(self):
        query = query_parser.parse_query("кухня высотой до 240 см")
        self.assertNotIn("exclude_corner", query)
        self.assertNotIn("corner_size_mode", query)

    def test_three_dimensions_preserve_axis_order(self):
        query = query_parser.parse_query("кухня 2х3х2.4 метра")
        self.assertEqual(query["length_cm"], 200)
        self.assertEqual(query["width_cm"], 300)
        self.assertNotIn("exclude_corner", query)
        self.assertNotIn("corner_size_mode", query)

    def test_catalog_dimension_extraction_is_not_reordered(self):
        self.assertEqual(extract_dimension_values("200x300"), (200, 300, 0, 0))

    def test_price_range_is_not_a_second_side(self):
        query = query_parser.parse_query("кухня от 2 до 3 м от 20 до 60 тыс")
        self.assertEqual(query["sub_category"], "прямой")
        self.assertEqual(query["min_price"], 20000)
        self.assertEqual(query["max_price"], 60000)

    def test_new_single_request_replaces_previously_inferred_corner(self):
        with patch("services.conversation.SESSIONS", {}):
            conversation.update_query(1, query_parser.parse_query("кухня 2 на 3 метра"))
            conversation.update_query(1, query_parser.parse_query("3 метра"))
            query = conversation.get_session(1)["query"]
            query_parser.normalize_corner_query(query, self.catalog)
            self.assertNotIn("exclude_corner", query)
            self.assertEqual(query["sub_category"], "прямой")
            self.assertNotIn("width_cm", query)

    def test_explicit_confirmation_of_inferred_corner_is_preserved(self):
        with patch("services.conversation.SESSIONS", {}):
            conversation.update_query(1, query_parser.parse_query("кухня 2 на 3 метра"))
            conversation.update_query(1, {"sub_category": "угловой"})
            conversation.update_query(1, query_parser.parse_query("3 метра"))
            query = conversation.get_session(1)["query"]
            query_parser.normalize_corner_query(query, self.catalog)
            self.assertEqual(query["sub_category"], "угловой")
            self.assertNotIn("exclude_corner", query)

    def test_summary_distinguishes_straight_and_two_side_ranges(self):
        single = format_search_summary(query_parser.parse_query("кухня от 2 до 3 м"), 1)
        self.assertIn("Тип: прямой", single)
        pair = format_search_summary(query_parser.parse_query("кухня 180–200 см и 280–300 см"), 4)
        self.assertIn("Стороны угла: от 280 до 300 × от 180 до 200 см", pair)


class SideInferenceJourneys(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(corner_tests.CornerPairJourneys.setUpClass.__func__)
    tearDownClass = classmethod(corner_tests.CornerPairJourneys.tearDownClass.__func__)
    setUp = corner_tests.CornerPairJourneys.setUp
    asyncTearDown = corner_tests.CornerPairJourneys.asyncTearDown
    transport = corner_tests.CornerPairJourneys.transport
    send = corner_tests.CornerPairJourneys.send
    click = corner_tests.CornerPairJourneys.click
    replies = corner_tests.CornerPairJourneys.replies

    async def test_single_side_automatically_selects_only_noncorner_subcategory(self):
        await self.send("кухня 3 метра")
        self.assertEqual(conversation.get_session(1)["query"]["sub_category"], "прямой")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["straight"])
        self.assertIsNone(conversation.get_current_question(1))

    async def test_two_ranges_find_both_catalog_orientations(self):
        await self.send("кухня 180–200 см и 280–300 см")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)],
                         ["exact", "rotated", "smaller", "smaller_rotated"])
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["max_length_cm"], 300)
        self.assertEqual(query["max_width_cm"], 200)

    async def test_range_pair_answer_is_sorted_after_selecting_corner(self):
        await self.send("кухня")
        await self.send("угловой")
        await self.send("от 180 до 200 см и от 280 до 300 см")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)],
                         ["exact", "rotated", "smaller", "smaller_rotated"])

    async def test_explicit_corner_one_side_asks_for_missing_side(self):
        await self.send("угловая кухня 3 метра")
        self.assertEqual(conversation.get_current_question(1), "width_cm")
        await self.send("2 метра")
        self.assertNotIn("exclude_corner", conversation.get_session(1)["query"])
        self.assertNotIn("straight", [p["ID"] for p in conversation.get_search_results(1)])

    async def test_open_range_ambiguity_can_be_resolved_with_named_sides(self):
        await self.send("кухня от 200 см и до 300 см")
        self.assertIn("pending_dimensions", conversation.get_session(1))
        await self.send("длина от 200 см, ширина до 300 см")
        self.assertNotIn("pending_dimensions", conversation.get_session(1))
        self.assertEqual(conversation.get_session(1)["query"]["sub_category"], "угловой")


if __name__ == "__main__":
    unittest.main()
