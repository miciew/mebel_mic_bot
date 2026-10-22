
from services.catalog import get_catalog


def validate_catalog():

    df = get_catalog()

    errors = []

    required = [
        "Название",
        "Цена",
        "Категория",
        "Фото"
    ]

    for index, row in df.iterrows():

        for field in required:

            if str(row[field]).strip() == "":
                errors.append(
                    f"Строка {index+2}: пустое поле '{field}'"
                )

    return errors