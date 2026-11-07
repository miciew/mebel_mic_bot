"""Поиск происхождения: два поля, составные значения и несколько обязательных условий."""
import unittest
from unittest.mock import patch

import pandas as pd

from config import ADMIN_ID, ITEM_MENU_SEARCH
from services import catalog, conversation
from services import search as search_service
from services.formatter import format_search_summary
from services.name_search import factory_matches, search_by_name
from services.search_explanation import explain_empty_search, relaxed_query
from services.search_fields import extract_search_fields, mask_search_fields
from services.unified_search import candidate_catalog, parse_search_request
import test_admin_search as admin_search_tests


def products():
    common = {"Название": "Милена", "Категория": "Спальня", "Подкатегория": "6 дв",
              "Цвет": "Белый", "Цена": 50000, "Размер": "300x200x220", "Фото": "", "Показывать": "Да"}
    return pd.DataFrame([
        dict(common, ID="MIC00001", Фабрика="Мебельная фабрика «Grand Miks»", Производитель="Казахстан, Алматы"),
        dict(common, ID="MIC00002", Фабрика="Grand Miks Казахстан", Производитель=""),
        dict(common, ID="MIC00003", Фабрика="Grand Miks", Производитель="Ставрополь"),
        dict(common, ID="MIC00004", Фабрика="Элегант", Производитель="Казахстан"),
        dict(common, ID="MIC00005", Фабрика="Grand Miks", Производитель="Казахстан", Цена=90000, Цвет="Серый"),
        dict(common, ID="MIC00006", Фабрика="Fortuna Home", Производитель="Ставрополь"),
        dict(common, ID="MIC00007", Фабрика="Grand Miks", Производитель="Казахстан", Категория="Шкаф"),
        dict(common, ID="MIC00008", Фабрика="Grand Miks", Производитель="Казахстан", Показывать="Нет"),
    ])


class OriginMatchingTests(unittest.TestCase):
    def test_either_field_and_compound_values_with_case_and_punctuation(self):
        for product in ({"Фабрика": "Казахстан, Алматы"}, {"Производитель": "КАЗАХСТАН / Алматы"},
                        {"Фабрика": None, "Производитель": "Казахстан"}):
            with self.subTest(product=product):
                self.assertTrue(factory_matches(product, "Казахстан"))
        self.assertTrue(factory_matches({"Фабрика": "Фабрика «Берёза-Люкс»"}, "береза люкс"))
        self.assertFalse(factory_matches({"Фабрика": "СуперКазахстан", "Производитель": ""}, "Казахстан"))
        self.assertFalse(factory_matches({"Фабрика": "GrandMiks"}, "miks"))

    def test_each_condition_required_even_when_stored_in_different_fields(self):
        self.assertTrue(factory_matches({"Фабрика": "Grand Miks", "Производитель": "Казахстан, Алматы"},
                                        ["grand miks", "казахстан"]))
        self.assertTrue(factory_matches({"Фабрика": "Grand Miks, Казахстан"}, ["grand miks", "казахстан"]))
        self.assertFalse(factory_matches({"Фабрика": "Grand Miks", "Производитель": "Ставрополь"},
                                         ["grand miks", "казахстан"]))
        # Слова одной фразы не склеиваются из разных полей.
        self.assertFalse(factory_matches({"Фабрика": "Grand", "Производитель": "Miks"}, "grand miks"))

    def test_absent_and_invalid_values_never_match(self):
        for query in ("", "!!!", [], ["grand miks", ""], None):
            with self.subTest(query=query):
                self.assertFalse(factory_matches({"Фабрика": "Grand Miks"}, query))
        self.assertFalse(factory_matches({"Фабрика": float("nan"), "Производитель": None}, "Казахстан"))


class OriginSearchTests(unittest.TestCase):
    def setUp(self):
        self.catalog = products()

    def search(self, text):
        request = parse_search_request(self.catalog, text, allow_llm=False, allow_unknown_name=True)
        return request.params, candidate_catalog(self.catalog, request.params)["ID"].tolist()

    def test_country_in_both_fields_and_country_inside_longer_value(self):
        params, identifiers = self.search("спальня Казахстан")
        self.assertEqual(params, {"category": "спальня", "factory": "казахстан"})
        self.assertEqual(identifiers, ["MIC00001", "MIC00002", "MIC00004", "MIC00005"])

    def test_country_abbreviation_and_company_words_use_whole_word_boundaries(self):
        self.catalog.loc[0, "Производитель"] = "РФ, Ставрополь"
        params, identifiers = self.search("спальня РФ")
        self.assertEqual(params["factory"], "рф")
        self.assertEqual(identifiers, ["MIC00001"])
        params, identifiers = self.search("спальня Miks")
        self.assertEqual(params["factory"], "miks")
        self.assertIn("MIC00001", identifiers)

    def test_compound_brand_and_country_are_both_required_in_any_order(self):
        for text in ("спальня Grand Miks Казахстан", "Казахстан спальня Grand Miks", "спальня Grand-Miks Казахстан"):
            with self.subTest(text=text):
                params, identifiers = self.search(text)
                self.assertEqual(set(params["factory"]), {"grand miks", "казахстан"})
                self.assertNotIn("name", params)
                self.assertEqual(identifiers, ["MIC00001", "MIC00002", "MIC00005"])

    def test_partial_brand_phrase_and_city_can_be_separate_conditions(self):
        params, identifiers = self.search("спальня Miks Алматы")
        self.assertEqual(params["factory"], ["miks", "алматы"])
        self.assertEqual(identifiers, ["MIC00001"])

    def test_model_color_category_budget_dimensions_stay_mandatory(self):
        params, identifiers = self.search("спальня Милена Grand Miks Казахстан белая до 60000 длина от 290 до 310 см")
        self.assertEqual(params["name"], "милена")
        self.assertEqual(params["category"], "спальня")
        self.assertEqual(params["color"], "белый")
        self.assertEqual(params["max_price"], 60000)
        self.assertEqual(params["min_length_cm"], 290)
        self.assertEqual(params["max_length_cm"], 310)
        self.assertEqual(set(params["factory"]), {"grand miks", "казахстан"})
        self.assertEqual(identifiers, ["MIC00001", "MIC00002"])

    def test_unknown_explicit_factory_is_not_dropped_when_country_is_known(self):
        params, identifiers = self.search("спальня фабрика Несуществующая производство Казахстан")
        self.assertEqual(params["factory"], ["несуществующая", "казахстан"])
        self.assertNotIn("name", params)
        self.assertEqual(identifiers, [])

    def test_unavailable_origin_does_not_relax_model_or_country_automatically(self):
        params, identifiers = self.search("спальня Милена Fortuna Home Казахстан")
        self.assertEqual(params["name"], "милена")
        self.assertEqual(params["factory"], ["fortuna home", "казахстан"])
        self.assertEqual(identifiers, [])
        explanation = explain_empty_search(self.catalog, params)
        self.assertTrue(any(option["groups"] == ["factory"] for option in explanation["options"]))
        relaxed = relaxed_query(params, ["factory"])
        self.assertEqual(relaxed["name"], "милена")
        self.assertEqual(relaxed["category"], "спальня")
        self.assertNotIn("factory", relaxed)

    def test_known_model_is_not_consumed_as_part_of_factory_name(self):
        self.catalog.loc[0, "Фабрика"] = "Милена Мебель"
        params, identifiers = self.search("спальня Милена")
        self.assertEqual(params["name"], "милена")
        self.assertNotIn("factory", params)
        self.assertGreater(len(identifiers), 1)

    def test_color_and_category_words_in_factory_do_not_become_origin_filters(self):
        self.catalog.loc[0, "Фабрика"] = "Белый Дом"
        params, identifiers = self.search("спальня белая")
        self.assertNotIn("factory", params)
        self.assertNotIn("name", params)
        self.assertGreater(len(identifiers), 1)

    def test_legacy_string_and_list_filters_are_normalized_and_missing_column_supported(self):
        for condition in ("КАЗАХСТАН", ["grand miks", "казахстан"]):
            with self.subTest(condition=condition):
                found = candidate_catalog(self.catalog, {"factory": condition})
                self.assertNotIn("MIC00003", found["ID"].tolist())
                self.assertNotIn("MIC00008", found["ID"].tolist())
        self.assertEqual(candidate_catalog(self.catalog.drop(columns="Фабрика"), {"factory": "Казахстан"})["ID"].tolist(),
                         ["MIC00001", "MIC00004", "MIC00005", "MIC00007"])
        self.assertTrue(candidate_catalog(self.catalog.drop(columns=["Фабрика", "Производитель"]),
                                          {"factory": "Казахстан"}).empty)
        self.assertTrue(candidate_catalog(self.catalog, {"name": "не существует", "factory": ["казахстан"]}).empty)

    def test_legacy_name_search_uses_same_origin_matching(self):
        found = search_by_name(self.catalog, "спальня Милена Grand Miks Казахстан")
        # Сам legacy-поиск не отвечает за видимость, но соблюдает остальные условия.
        self.assertEqual([p["ID"] for p in found], ["MIC00001", "MIC00002", "MIC00005", "MIC00008"])

    def test_summary_uses_joint_label_for_legacy_and_multiple_conditions(self):
        for value, shown in (("казахстан", "казахстан"), (["grand miks", "казахстан"], "grand miks, казахстан")):
            with self.subTest(value=value):
                text = format_search_summary({"factory": value, "name": "милена"}, 1)
                self.assertIn("Фабрика / производитель: " + shown, text)
                self.assertIn("Модель: милена", text)

    def test_production_label_all_separators_never_becomes_model(self):
        for label in ("производство", "производитель", "фабрика"):
            for separator in (": ", " ", "="):
                with self.subTest(label=label, separator=separator):
                    params, identifiers = self.search(f"спальни {label}{separator}Казахстан")
                    self.assertEqual(params, {"category": "спальня", "factory": "казахстан"})
                    self.assertEqual(identifiers, ["MIC00001", "MIC00002", "MIC00004", "MIC00005"])

    def test_multiple_explicit_fields_and_multiword_values(self):
        for separator in (": ", " ", "="):
            with self.subTest(separator=separator):
                params, identifiers = self.search(
                    f"категория{separator}спальни производство{separator}Казахстан фабрика{separator}Grand Miks "
                    f"модель{separator}Милена цвет{separator}белый бюджет{separator}60000")
                self.assertEqual(set(params["factory"]), {"grand miks", "казахстан"})
                self.assertEqual(params["name"], "милена")
                self.assertEqual(params["category"], "спальня")
                self.assertEqual(params["color"], "белый")
                self.assertEqual(params["max_price"], 60000)
                self.assertEqual(identifiers, ["MIC00001", "MIC00002"])

    def test_explicit_factory_unknown_suffix_is_not_inferred_as_a_model(self):
        for separator in (": ", " ", "="):
            with self.subTest(separator=separator):
                params, identifiers = self.search(f"спальня фабрика{separator}Grand Miks Несуществующая")
                self.assertNotIn("name", params)
                self.assertEqual(params["factory"], "grand miks несуществующая")
                self.assertEqual(identifiers, [])

    def test_explicit_factory_matching_model_name_takes_priority(self):
        self.catalog.loc[0, "Фабрика"] = "Милена"
        params, identifiers = self.search("спальня фабрика=Милена")
        self.assertNotIn("name", params)
        self.assertEqual(params["factory"], "милена")
        self.assertEqual(identifiers, ["MIC00001"])

    def test_explicit_color_value_does_not_become_existing_model(self):
        self.catalog.loc[0, "Название"] = "Белый"
        params, identifiers = self.search("спальня цвет=белый")
        self.assertNotIn("name", params)
        self.assertEqual(params["color"], "белый")
        self.assertGreater(len(identifiers), 1)

    def test_explicit_unknown_model_preserved_and_origin_value_not_sent_to_ai(self):
        with patch("services.query_parser.ask_llm_manager", side_effect=AssertionError("Explicit fields")):
            request = parse_search_request(self.catalog, "спальня модель=Неизвестная модель; производство: Казахстан")
        self.assertEqual(request.params["name"], "неизвестная модель")
        self.assertEqual(request.params["factory"], "казахстан")
        self.assertTrue(candidate_catalog(self.catalog, request.params).empty)

    def test_dimensions_equal_separator_preserves_units_and_bounds(self):
        for separator in (": ", " ", "="):
            with self.subTest(separator=separator):
                params, identifiers = self.search(
                    f"спальни производство{separator}Казахстан длина{separator}от 2,9 до 3,1 м ширина{separator}до 2 м")
                self.assertEqual(params["min_length_cm"], 290)
                self.assertEqual(params["max_length_cm"], 310)
                self.assertEqual(params["max_width_cm"], 200)
                self.assertNotIn("name", params)
                self.assertGreater(len(identifiers), 0)

    def test_color_value_ends_before_free_budget(self):
        for text in ("спальни цвет белый до 60000", "спальни цвет=белый. До 60 тысяч.",
                     "спальни цвет: белый от 40 тыс до 60 тыс"):
            with self.subTest(text=text):
                params, identifiers = self.search(text)
                self.assertEqual(params["color"], "белый")
                self.assertEqual(params["max_price"], 60000)
                self.assertNotIn("name", params)
                self.assertNotIn("MIC00005", identifiers)

    def test_explicit_size_ends_model_value(self):
        params, identifiers = self.search("категория=спальня модель=Милена размер=300x200x220 см производство Казахстан")
        self.assertEqual(params["name"], "милена")
        self.assertEqual(params["length_cm"], 300)
        self.assertEqual(params["width_cm"], 200)
        self.assertEqual(params["height_cm"], 220)
        self.assertEqual(params["factory"], "казахстан")
        self.assertGreater(len(identifiers), 0)

    def test_empty_value_requires_clarification_instead_of_silent_filter_removal(self):
        for text in ("спальня производство=", "спальня фабрика: цвет белый"):
            with self.subTest(text=text):
                request = parse_search_request(self.catalog, text, allow_llm=False)
                self.assertIn("Укажите значение поля", request.error)
        invalid_size = parse_search_request(self.catalog, "спальня размер=неизвестно", allow_llm=False)
        self.assertIn("Укажите размер", invalid_size.error)

    def test_question_candidates_and_legacy_search_apply_same_origin_filter_and_cache_key(self):
        frame = self.catalog.loc[self.catalog["Показывать"] == "Да"]
        kazakhstan = {"category": "спальня", "factory": "казахстан"}
        stavropol = dict(kazakhstan, factory="ставрополь")
        candidates = search_service.filter_for_question(frame, kazakhstan)
        self.assertEqual(candidates["ID"].tolist(), ["MIC00001", "MIC00002", "MIC00004", "MIC00005"])
        cache = {}
        with (patch("services.search.get_catalog", return_value=frame),
              patch("services.search.need_llm", return_value=False), patch("services.search.log_search"),
              patch("services.search.get_cache", side_effect=cache.get),
              patch("services.search.set_cache", side_effect=lambda key, value: cache.update({key: value}))):
            first = search_service.search("спальни производство Казахстан", kazakhstan)
            second = search_service.search("спальни производство Ставрополь", stavropol)
            self.assertEqual({p["ID"] for p in first}, {"MIC00001", "MIC00002", "MIC00004", "MIC00005"})
            self.assertEqual({p["ID"] for p in second}, {"MIC00003", "MIC00006"})
            self.assertEqual(len(cache), 2)


class ExplicitFieldBoundariesTests(unittest.TestCase):
    def test_next_label_delimits_value_and_quoted_labels_are_not_new_fields(self):
        text = 'спальни производство: Казахстан фабрика="Мебельная фабрика Новый Дом" цвет=белый'
        fields = extract_search_fields(text)
        self.assertEqual([(field.key, field.value) for field in fields],
                         [("factory", "Казахстан"), ("factory", "Мебельная фабрика Новый Дом"), ("color", "белый")])
        self.assertEqual(mask_search_fields(text, fields).strip(), "спальни")

    def test_newline_or_semicolon_keeps_following_free_text_out_of_field(self):
        for separator in ("\n", ";"):
            with self.subTest(separator=separator):
                text = "производство Казахстан" + separator + "Милена"
                fields = extract_search_fields(text)
                self.assertEqual(fields[0].value, "Казахстан")
                self.assertIn("Милена", mask_search_fields(text, fields))


class OriginRoutingTests(unittest.IsolatedAsyncioTestCase):
    send = admin_search_tests.AdminSearchTests.send
    press = admin_search_tests.AdminSearchTests.press
    buttons = admin_search_tests.AdminSearchTests.buttons
    mode = admin_search_tests.AdminSearchTests.mode
    reply_keyboard = admin_search_tests.AdminSearchTests.reply_keyboard
    asyncTearDown = admin_search_tests.AdminSearchTests.asyncTearDown
    transport = admin_search_tests.AdminSearchTests.transport

    async def asyncSetUp(self):
        await admin_search_tests.AdminSearchTests.asyncSetUp(self)
        # Рабочий get_catalog уже отфильтровывает «Показывать=Нет» при загрузке.
        self.products = products().query('`Показывать` == "Да"').copy()
        self.stack.enter_context(patch.object(catalog, "CATALOG_CACHE", self.products))

    async def test_customer_and_admin_use_both_origins_without_changing_mode(self):
        for owner in (1, ADMIN_ID):
            with self.subTest(owner=owner):
                if owner == ADMIN_ID:
                    await admin_search_tests.AdminSearchTests.open_search(self)
                else:
                    await self.send(ITEM_MENU_SEARCH, user=owner)
                await self.send("спальня Милена Grand Miks Казахстан белая до 60000", user=owner)
                session = conversation.get_session(owner)
                self.assertEqual(session["query"]["factory"], ["grand miks", "казахстан"])
                self.assertEqual([p["ID"] for p in session["search_results"]], ["MIC00001", "MIC00002"])
                self.assertTrue(any("Фабрика / производитель:" in (m.text or "") for m in self.messages))
                self.assertEqual(self.mode(owner), "admin" if owner == ADMIN_ID else "client")

    async def test_screenshot_request_all_forms_without_model_customer_and_admin(self):
        for owner in (1, ADMIN_ID):
            for separator in (": ", " ", "="):
                with self.subTest(owner=owner, separator=separator):
                    if owner == ADMIN_ID:
                        await admin_search_tests.AdminSearchTests.open_search(self)
                    else:
                        await self.send(ITEM_MENU_SEARCH, user=owner)
                    await self.send(f"спальни производство{separator}Казахстан", user=owner)
                    session = conversation.get_session(owner)
                    self.assertEqual(session["query"]["factory"], "казахстан")
                    self.assertNotIn("name", session["query"])
                    self.assertEqual({p["ID"] for p in session["search_results"]},
                                     {"MIC00001", "MIC00002", "MIC00004", "MIC00005"})
                    self.assertEqual(self.mode(owner), "admin" if owner == ADMIN_ID else "client")

    async def test_incomplete_field_does_not_replace_existing_query(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("спальни производство=Казахстан")
        previous = conversation.get_session(1)["query"].copy()
        await self.send("фабрика=")
        self.assertIn("Укажите значение поля", self.messages[-1].text)
        self.assertEqual(conversation.get_session(1)["query"], previous)


if __name__ == "__main__":
    unittest.main()
