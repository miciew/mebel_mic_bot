"""Дата рождения: разные форматы AI → date → числовая ячейка Sheets."""
import unittest
from datetime import date

from services.crm.customer_edit import format_customer_edit, parse_customer_edit
from services.crm.customer_fields import CustomerError, birth_date, search_customers
from services.crm.customer_parser import validate_response
from services.crm.mapping import EPOCH, decode, encode, number_format
from services.crm.migrations import plan_initialization
from services.crm.schema import BY_KEY
import test_crm_customer_text as text_tests
from test_crm_customers import VALUES


TODAY = date(2026, 10, 29)
DOB = date(1993, 5, 2)
FORMATS = (
    "02.05.1993", "02.05.1993 г", "02.05.1993г.", "02/05/1993 г.",
    "2-5-1993", "02. 05. 1993 года", "1993-05-02", "1993-05-02 г.",
    "2 мая 1993г", "02 мая 1993 г.", "2 май 1993 год", "02 МАЯ 1993Г.",
    "2\u00a0мая\u00a01993\u00a0г.",
)


class CustomerDateNormalizationTests(unittest.TestCase):
    def test_numeric_and_text_formats_normalize_to_same_date(self):
        for value in FORMATS:
            with self.subTest(value=value):
                self.assertEqual(birth_date(value, today=TODAY), DOB)

    def test_all_month_names_and_abbreviations(self):
        variants = ("янв.", "февраль", "марта", "апр.", "май", "июнь", "июл.",
                    "авг.", "сент.", "октябрь", "ноября", "дек.")
        for month, name in enumerate(variants, 1):
            with self.subTest(month=name):
                self.assertEqual(birth_date(f"2 {name} 1993 г.", today=TODAY), date(1993, month, 2))

    def test_invalid_future_and_ambiguous_short_year_are_not_guessed(self):
        for value in ("31.02.1993 г", "29 февраля 1993г", "02.13.1993", "00.05.1993",
                      "02.05.93", "05/02.1993", "1993-05-02T00:00:00", "30.10.2026 г."):
            with self.subTest(value=value), self.assertRaises(CustomerError):
                birth_date(value, today=TODAY)
        self.assertEqual(birth_date("29 февраля 2000 г.", today=TODAY), date(2000, 2, 29))

    def test_ai_may_change_format_but_not_date(self):
        for source in FORMATS:
            for answer in ("1993-05-02", "2 мая 1993г", "02.05.1993 г."):
                with self.subTest(source=source, answer=answer):
                    result = validate_response({"fields": {"birth_date": answer}}, f"ДР: {source}", today=TODAY)
                    self.assertEqual(result.fields["birth_date"], DOB)

    def test_ai_date_must_be_explicit_in_source_with_full_year(self):
        for source in ("ДР: 12.05.1993", "ДР: 02.05.1994", "ДР: 02.06.1993", "ДР: 02.05.93",
                       "телефон: 80205199301", "паспорт: 0002 051993", "ДР: 002.05.1993",
                       "ДР: 02.05.19933", "Иванов Иван", "ДР: 31.02.1993"):
            with self.subTest(source=source), self.assertRaises(CustomerError):
                validate_response({"fields": {"birth_date": "2 мая 1993г"}}, source, today=TODAY)

    def test_name_and_other_fields_still_require_original_text(self):
        with self.assertRaises(CustomerError):
            validate_response({"fields": {"name": "Петров Иван"}}, "Иванов Иван 02.05.1993")

    def test_manual_form_uses_same_date_normalization(self):
        form = format_customer_edit(dict(VALUES, birth_date=DOB))
        for value in FORMATS:
            with self.subTest(value=value):
                edited = parse_customer_edit(form.replace("2 мая 1993г", value), today=TODAY)
                self.assertEqual(edited["birth_date"], DOB)

    def test_name_and_birth_date_search_consumes_year_suffix(self):
        customer = dict(VALUES, customer_id="CUST-TEST", birth_date=DOB)
        other = dict(customer, customer_id="CUST-OTHER", birth_date=date(1994, 5, 2))
        for value in FORMATS:
            with self.subTest(value=value):
                self.assertEqual(search_customers([customer, other], "Иванов " + value), [customer])

    def test_sheets_date_is_numeric_and_keeps_full_century(self):
        column = BY_KEY["customers"].by_key["birth_date"]
        encoded = encode(column, DOB)
        self.assertEqual(encoded, {"numberValue": (DOB - EPOCH).days})
        self.assertEqual(decode(column, encoded["numberValue"]), DOB)
        self.assertEqual(number_format(column), {"type": "DATE", "pattern": "dd.mm.yy"})
        self.assertEqual(number_format(BY_KEY["schedule"].by_key["due_date"]),
                         {"type": "DATE", "pattern": 'dd mmmm yyyy"г"'})


class CustomerDateWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await text_tests.CustomerTextWorkflowTests.asyncSetUp(self)

    async def test_ai_to_persistent_draft_local_edit_and_numeric_sheets_write(self):
        source = "Иванов Иван Иванович 02.05.1993 г +79281234567"
        self.parser.side_effect = lambda text, **kwargs: validate_response({"fields": {
            "name": VALUES["name"], "phone": VALUES["phone"], "birth_date": "2 мая 1993г"}}, text, **kwargs)
        draft = await self.workflow.start(100, 100, "Сотрудник")
        draft = self.workflow.collect_text(draft, 1, source)
        draft = await self.workflow.prepare_text(draft)
        self.assertEqual(draft["stage"], "review")
        self.assertEqual(self.store.active(100, 100)["payload"]["values"]["birth_date"], DOB)
        draft = self.workflow.edit_text(draft)
        form = format_customer_edit(self.workflow.values(draft["payload"]))
        draft = self.workflow.collect_edit(draft, 2, form.replace("2 мая 1993г", "02/05/1993 г."))
        draft = await self.workflow.apply_edit(draft)
        await self.workflow.commit(draft)
        self.parser.assert_called_once()
        rows = self.repo.transport.rows["Клиенты"]
        self.assertEqual(rows[1][rows[0].index("Дата рождения")], (DOB - EPOCH).days)
        requests = self.repo.transport.writes[-1]
        self.assertTrue(any(request.get("updateCells", {}).get("rows", [{}])[0].get("values", [{}])[0]
                            .get("userEnteredFormat", {}).get("numberFormat") ==
                            {"type": "DATE", "pattern": "dd.mm.yy"} for request in requests))

    async def test_initialization_updates_birth_date_format_without_cell_values(self):
        transport = self.repo.transport
        plan = plan_initialization(transport.structure(), transport.values(list(transport.rows)), transport.writer_email)
        self.assertFalse(any("updateCells" in request for request in plan.requests))
        formats = [request["repeatCell"] for request in plan.requests if "repeatCell" in request]
        self.assertEqual(sum(request["cell"].get("userEnteredFormat", {}).get("numberFormat") ==
                             {"type": "DATE", "pattern": "dd.mm.yy"} for request in formats), 1)
