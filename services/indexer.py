from collections import defaultdict
import re

INDEX = {
    "category": defaultdict(list),
    "color": defaultdict(list),
    "material": defaultdict(list),
    "sub_category": defaultdict(list),
    "words": defaultdict(set),  # Новый обратный индекс слов
}


def build_index(df):
    """
    Строит быстрые индексы каталога.
    """

    global INDEX

    INDEX = {
        "category": defaultdict(list),
        "color": defaultdict(list),
        "material": defaultdict(list),
        "sub_category": defaultdict(list),
        "words": defaultdict(set),
    }

    for _, row in df.iterrows():

        item = row.to_dict()

        # Индексы по полям
        INDEX["category"][item["search_category"]].append(item)
        INDEX["color"][item["search_color"]].append(item)
        INDEX["material"][item["search_material"]].append(item)
        INDEX["sub_category"][item["search_subcategory"]].append(item)

        # Обратный индекс слов
        text = item.get("search_text", "")

        words = re.findall(r"\w+", text.lower())

        for word in words:

            if len(word) >= 3:
                INDEX["words"][word].add(item["ID"])

    return INDEX


def get_index():
    return INDEX

def search_word(word):
    """
    Возвращает список ID товаров,
    содержащих указанное слово.
    """

    word = word.lower().strip()

    return list(
        INDEX["words"].get(word, set())
    )