"""Категории и подкатегории для просмотра кнопками, без разбора запроса и LLM."""
from dataclasses import dataclass
from hashlib import sha256

import pandas as pd

from services.formatter import get_product_id
from services.search import sort_products
from services.unified_search import visible_catalog

ALL = "all"
OTHER = "other"


def text(value):
    value = " ".join(str(value).split()) if value is not None else ""
    return "" if value.casefold() in ("nan", "none", "null") else value


def key(value):
    return text(value).casefold().replace("ё", "е")


def token(value):
    return sha256(key(value).encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class Section:
    token: str
    label: str
    count: int


class CatalogBrowser:
    def __init__(self, catalog):
        source = catalog.copy() if catalog is not None else pd.DataFrame()
        self.columns = list(source.columns)
        identifiers = pd.Series([get_product_id(product).casefold() for product in source.to_dict("records")],
                                index=source.index, dtype=str)
        source = source.loc[identifiers.ne("") & ~identifiers.duplicated(keep=False)]
        self.frame = visible_catalog(source)
        for column, internal in (("Категория", "__category"), ("Подкатегория", "__subcategory")):
            self.frame[internal] = self.frame[column].map(key) if column in self.frame else ""
        self.frame = self.frame.loc[self.frame["__category"].ne("")]

    def categories(self):
        return [Section(token(value), text(rows.iloc[0]["Категория"]), len(rows))
                for value, rows in self.frame.groupby("__category", sort=True)]

    def category(self, category_token):
        choices = [choice for choice in self.categories() if choice.token == category_token]
        if len(choices) != 1:
            raise ValueError("Категория больше недоступна. Выберите другую.")
        return choices[0]

    def category_rows(self, category_token):
        self.category(category_token)
        return self.frame.loc[self.frame["__category"].map(token).eq(category_token)]

    def subcategories(self, category_token):
        rows = self.category_rows(category_token)
        if not rows["__subcategory"].ne("").any():
            return []
        return [Section(token(value) if value else OTHER,
                        text(group.iloc[0]["Подкатегория"]) if value else "Прочие", len(group))
                for value, group in rows.groupby("__subcategory", sort=True)]

    def selection(self, category_token, subcategory_token=ALL):
        category = self.category(category_token)
        rows = self.category_rows(category_token)
        if subcategory_token == ALL:
            return category.label, rows
        choices = [choice for choice in self.subcategories(category_token) if choice.token == subcategory_token]
        if len(choices) != 1:
            raise ValueError("Подкатегория больше недоступна. Выберите другую.")
        rows = rows.loc[rows["__subcategory"].eq("") if subcategory_token == OTHER
                        else rows["__subcategory"].map(token).eq(subcategory_token)]
        return f"{category.label} → {choices[0].label}", rows

    def products(self, category_token, subcategory_token=ALL, *, limit):
        label, rows = self.selection(category_token, subcategory_token)
        return label, sort_products(rows).loc[:, self.columns].head(limit).to_dict("records"), len(rows)
