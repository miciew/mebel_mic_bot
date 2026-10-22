"""Price regression tests without network clients or catalog loading."""
import ast
from pathlib import Path
import unittest


PARSER = Path(__file__).resolve().parents[1] / "services" / "query_parser.py"
tree = ast.parse(PARSER.read_text(encoding="utf-8"))
start = next(i for i, node in enumerate(tree.body)
             if isinstance(node, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "_PRICE_NUMBER"
                     for t in node.targets))
end = next(i for i, node in enumerate(tree.body)
           if isinstance(node, ast.FunctionDef) and node.name == "extract_dimensions")
imports = ast.parse("import re\nfrom decimal import Decimal, InvalidOperation\n").body
from services.dimensions import parse_dimension_constraints
namespace = {"parse_dimension_constraints": parse_dimension_constraints}
exec(compile(ast.Module(body=imports + tree.body[start:end], type_ignores=[]),
             str(PARSER), "exec"), namespace)


class PriceParserTests(unittest.TestCase):
    def test_price_ranges(self):
        cases = [
            ("не дороже 35000", None, 35000),
            ("не   дороже 35000", None, 35000),
            ("не дешевле 20 тыс", 20000, None),
            ("до 45 000", None, 45000),
            ("до 45\u00a0000", None, 45000),
            ("до 45\u202f000", None, 45000),
            ("до 45.000", None, 45000),
            ("до 1.200.000", None, 1200000),
            ("до 45к", None, 45000),
            ("ДО 45K", None, 45000),
            ("до 45,5 тыс", None, 45500),
            ("до 45.5 тыс.", None, 45500),
            ("от 20 тыс до 30000", 20000, 30000),
            ("от 20 до 30 тыс", 20000, 30000),
            ("от 1 до 1,5 млн", 1000000, 1500000),
            ("от 100000 рублей до 150000₽", 100000, 150000),
            ("минимум 70000 максимум 90000", 70000, 90000),
            ("не менее 100 не более 200", 100, 200),
            ("не ниже 100 не выше 200", 100, 200),
            ("дороже 100 дешевле 200", 100, 200),
            ("макс. 45 тысяч", None, 45000),
            ("до 100,50 руб", None, 100.5),
            ("от 2 метров до 3 метров", None, None),
            ("до 300см", None, None),
            ("до 3 мм", None, None),
            ("до 2x3", None, None),
            ("до 2 × 3 м до 45000", None, 45000),
            ("до 2 на 3 м до 45000", None, 45000),
            ("кухня до 3 метров до 100000 рублей", None, 100000),
            ("от 2 метров от 20000 рублей", 20000, None),
            ("диван", None, None),
            ("", None, None),
        ]
        for text, minimum, maximum in cases:
            with self.subTest(text=text):
                self.assertEqual(namespace["extract_min_price"](text), minimum)
                self.assertEqual(namespace["extract_price"](text), maximum)


if __name__ == "__main__":
    unittest.main()
