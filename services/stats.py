
from services.catalog import get_catalog


def catalog_stats():

    df = get_catalog()

    return {
        "Всего товаров": len(df),
        "В наличии": len(df[df["Наличие"] == "В наличии"]),
        "Акций": df["Акция"].sum(),
        "Хитов": df["Хит продаж"].sum(),
    }