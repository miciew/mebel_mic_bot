"""Offline browser-test server: real FastAPI/search, fixture catalog and fake photo encoder.

Run only from Playwright. This file is not imported by the production application.
"""
import io
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.responses import Response
import pandas as pd
from PIL import Image
import uvicorn

from api.app import create_app
from api.schemas import Health
from api.settings import Settings
from services import catalog, card_settings, query_parser

MEDIA_ORIGIN = "http://127.0.0.1:8011"


def fixture_catalog():
    rows = [
        {"ID": "00125", "Название": "Анна", "Категория": "Кухня", "Подкатегория": "Прямой", "Цена": 70000,
         "Цвет": "Белый", "Размер": "220x60x90x55", "Хит продаж": "Да"},
        {"ID": "MIC00002", "Название": "Анна", "Категория": "Кухня", "Подкатегория": "Прямой", "Цена": 90000,
         "Цвет": "Серый", "Размер": "240x60x90x60", "Хит продаж": "Да"},
        {"ID": "MIC00265", "Название": "Невада", "Категория": "Спальня", "Подкатегория": "Кровать", "Цена": 192400,
         "Цвет": "Бежевый", "Размер": "200x160x100", "Механизм": "Подъемный", "Хит продаж": "Да"},
        {"ID": "WARDROBE", "Название": "Берёза", "Категория": "Шкаф", "Подкатегория": "Прямой", "Цена": None,
         "Цвет": "Белый", "Размер": "60x160x225x55", "Хит продаж": "Да"},
        {"ID": "CORNER", "Название": "Эстель", "Категория": "Кухня", "Подкатегория": "Угловой", "Цена": 100000,
         "Цвет": "Белый", "Размер": "250x150x90x60"},
    ]
    for index in range(30):
        rows.append({"ID": f"SOFA{index:03}", "Название": f"Милан {index + 1}", "Категория": "Диван",
            "Подкатегория": "Прямой", "Цена": 50000 + index * 1000, "Цвет": "Серый", "Размер": "220x90x80x60",
            "Механизм": "Дельфин / Выкатной"})
    for index, row in enumerate(rows):
        row.update({"Показывать": "Да", "Приоритет": index, "Наличие": "Под заказ", "Материал": "Ткань" if row["Категория"] == "Диван" else "МДФ",
            "Фото": f"{MEDIA_ORIGIN}/fixture-media/{row['Категория']}.svg", "Сроки доставки": "Уточните у менеджера",
            "Описание": "Мебель из тестового каталога. Данные предназначены только для проверки интерфейса."})
    return pd.DataFrame(rows).fillna({"Хит продаж": "Нет"})


class FixtureCatalog:
    def __init__(self):
        self.data = fixture_catalog()

    async def start(self):
        catalog.CATALOG_CACHE = self.data
        catalog.QUESTIONS_CACHE = pd.DataFrame()
        card_settings._settings = None
        card_settings._search_limit = 2
        query_parser.ask_llm = lambda *_args, **_kwargs: {"success": False}
        def forbidden():
            raise AssertionError("External network forbidden in browser tests")
        catalog._fetch_sheets = forbidden

    async def close(self):
        pass

    def frame(self):
        return self.data

    def health(self):
        return Health(status="ok", catalog_loaded=True, products=len(self.data))


class FixturePhotos:
    def __init__(self, source):
        async def search(_data, **_kwargs):
            return source.data.to_dict("records")
        self.service = SimpleNamespace(search=search)

    async def start(self):
        pass

    async def close(self):
        pass

    async def run(self, operation):
        return await operation(self.service)


def create_fixture_app():
    source = FixtureCatalog()
    app = create_app(Settings(cors_origins=("http://127.0.0.1:3100",)), runtime=source, photo_runtime=FixturePhotos(source))

    @app.get("/fixture-upload.jpg")
    def upload():
        buffer = io.BytesIO()
        Image.new("RGB", (80, 60), "beige").save(buffer, format="JPEG")
        return Response(buffer.getvalue(), media_type="image/jpeg")

    @app.get("/fixture-media/{kind}.svg")
    def media(kind: str):
        # Simple local illustrations make screenshots independent of third-party media.
        if kind == "Кухня":
            furniture = '<path fill="#c7b69d" d="M100 155h600v240H100z"/><path fill="#ece3d3" d="M95 250h610v18H95z"/><path stroke="#8a775d" stroke-width="3" d="M250 270v125m150-125v125m150-125v125M100 240h600"/><path fill="#907860" d="M100 145h600v92H100z"/><path stroke="#c7b69d" stroke-width="2" d="M250 145v92m150-92v92m150-92v92"/><ellipse cx="592" cy="256" rx="40" ry="6" fill="#71695e"/>'
        elif kind == "Шкаф":
            furniture = '<rect x="220" y="95" width="360" height="340" rx="8" fill="#cdbfa9"/><path stroke="#9b8568" stroke-width="3" d="M400 95v340"/><path stroke="#6f5941" stroke-width="5" d="M385 240v55m30-55v55"/>'
        elif kind == "Спальня":
            furniture = '<rect x="150" y="170" width="500" height="170" rx="45" fill="#b6a48c"/><path fill="#e8ddc9" d="m145 280 510 0 35 140H110z"/><rect x="190" y="230" width="180" height="70" rx="20" fill="#f5eddf"/><rect x="430" y="230" width="180" height="70" rx="20" fill="#f5eddf"/>'
        else:
            furniture = '<rect x="155" y="230" width="490" height="140" rx="35" fill="#ac9b86"/><rect x="135" y="300" width="530" height="110" rx="30" fill="#b9aa94"/><rect x="120" y="285" width="75" height="120" rx="25" fill="#a3917b"/><rect x="605" y="285" width="75" height="120" rx="25" fill="#a3917b"/><path stroke="#695746" stroke-width="8" d="M170 405v35m460-35v35"/>'
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 600"><rect width="800" height="600" fill="#e8dfd1"/><path fill="#d6c8b6" d="M0 380h800v220H0z"/><path stroke="#d4c7b5" d="M60 0v380m680-380v380"/>{furniture}<path fill="#9b876b" d="M715 340h35l-5 70h-25z"/><path stroke="#7c876c" stroke-width="10" d="M732 350v-110m0 50-35-30m35 10 30-30"/></svg>'
        return Response(svg, media_type="image/svg+xml")
    return app


if __name__ == "__main__":
    uvicorn.run(create_fixture_app(), host="127.0.0.1", port=8011, access_log=False)
