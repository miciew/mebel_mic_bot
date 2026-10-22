"""Dropbox REST: повторяемая загрузка без перезаписи чужих файлов."""
import hashlib
import json
import re
import time
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

import requests


def safe_name(value):
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(value))
    text = re.sub(r"\s+", " ", text).strip(" .")[:100].rstrip(" .")
    return text or "Без названия"


def media_path(product, identifier, number, extension, operation=""):
    factory = safe_name(product.get("Фабрика") or "Общие")
    name = "_".join(safe_name(v) for v in (product["Категория"], product["Название"], identifier))
    if operation:
        name += "_add_" + safe_name(operation)
    return f"/Мебель/{factory}/{name}_{number:02d}.{extension}"


def content_hash(data):
    return hashlib.sha256(b"".join(hashlib.sha256(data[i:i + 4194304]).digest()
                                   for i in range(0, len(data), 4194304))).hexdigest()


class DropboxStorage:
    def __init__(self, app_key="", app_secret="", refresh_token="", access_token=""):
        self.app_key, self.app_secret, self.refresh_token = app_key, app_secret, refresh_token
        self.token = access_token
        self.expires = 0
        self.session = requests.Session()

    def check_config(self):
        if self.refresh_token.startswith("sl."):
            raise ValueError(
                "В DROPBOX_REFRESH_TOKEN указан access token. "
                "Для временного доступа перенесите его в DROPBOX_ACCESS_TOKEN "
                "и очистите DROPBOX_REFRESH_TOKEN. Для постоянного доступа "
                "получите refresh_token через OAuth с token_access_type=offline."
            )
        if not self.token and not (self.app_key and self.app_secret and self.refresh_token):
            raise ValueError("Не настроен Dropbox бота: нужны DROPBOX_APP_KEY, DROPBOX_APP_SECRET и DROPBOX_REFRESH_TOKEN в .env.")

    def _token(self):
        self.check_config()
        if self.refresh_token and self.app_key and self.app_secret and time.time() >= self.expires:
            response = self.session.post("https://api.dropboxapi.com/oauth2/token", data={
                "grant_type": "refresh_token", "refresh_token": self.refresh_token,
                "client_id": self.app_key, "client_secret": self.app_secret}, timeout=30)
            if not response.ok:
                try:
                    error = response.json().get("error")
                except (ValueError, AttributeError):
                    error = None
                if error == "invalid_grant":
                    raise ValueError("Авторизация Dropbox: refresh token недействителен или отозван. "
                                     "Получите новый refresh_token для этого приложения через OAuth.")
                if error == "invalid_client":
                    raise ValueError("Авторизация Dropbox: неверные DROPBOX_APP_KEY или DROPBOX_APP_SECRET. "
                                     "Проверьте данные одного и того же приложения Dropbox.")
                raise ValueError(f"Авторизация Dropbox: HTTP {response.status_code}. Проверьте настройки бота.")
            payload = response.json()
            self.token = payload["access_token"]
            self.expires = time.time() + payload.get("expires_in", 14400) - 60
        return self.token

    def _request(self, route, payload, data=None, allow_conflict=False):
        headers = {"Authorization": "Bearer " + self._token()}
        if data is None:
            response = self.session.post("https://api.dropboxapi.com/2/" + route,
                                         headers=headers, json=payload, timeout=60)
        else:
            headers.update({"Content-Type": "application/octet-stream",
                            "Dropbox-API-Arg": json.dumps(payload, ensure_ascii=True)})
            response = self.session.post("https://content.dropboxapi.com/2/" + route,
                                         headers=headers, data=data, timeout=90)
        if response.status_code == 409 and allow_conflict:
            return None
        if not response.ok:
            if response.status_code == 401:
                self.expires = 0
            detail = response.text
            # Dropbox может вернуть обычный текст вместо JSON. Не показываем секреты.
            for secret in (self.token, self.refresh_token, self.app_secret, self.app_key):
                if secret:
                    detail = detail.replace(secret, "[скрыто]")
            detail = re.sub(r"sl\.[A-Za-z0-9_.-]+", "[скрыто]", detail)
            if "missing_scope" in detail or "required scope" in detail.casefold() or "required_scope" in detail:
                scope = "sharing.write" if route == "sharing/create_shared_link_with_settings" else (
                    "sharing.read" if route == "sharing/list_shared_links" else "право для этого метода")
                raise ValueError(f"Dropbox: токену не хватает права {scope}. "
                                 "Включите его в App Console → Permissions, сохраните настройки "
                                 "и получите новый токен: старый токен не получает новые права автоматически.")
            detail = " ".join(detail.split())[:500]
            explanation = f" Причина: {detail}" if detail else ""
            raise ValueError(f"Dropbox: HTTP {response.status_code} ({route}).{explanation} "
                             "Проверьте доступ и повторите сохранение.")
        return response.json()

    def upload(self, path, data):
        # Создание каталога идемпотентно, но конфликт с файлом не игнорируется.
        parts = path.split("/")[1:-1]
        for end in range(1, len(parts) + 1):
            folder = "/" + "/".join(parts[:end])
            result = self._request("files/create_folder_v2", {"path": folder, "autorename": False}, allow_conflict=True)
            if result is None:
                metadata = self._request("files/get_metadata", {"path": folder})
                if metadata.get(".tag") != "folder":
                    raise ValueError("Папка Dropbox занята файлом")
        result = self._request("files/upload", {"path": path, "mode": "add", "autorename": False,
                                                "strict_conflict": True, "mute": True}, data=data, allow_conflict=True)
        if result is None:
            result = self._request("files/get_metadata", {"path": path})
        if result.get("content_hash") != content_hash(data):
            raise ValueError("В Dropbox уже есть другой файл с таким именем. Перезапись запрещена.")
        return self.public_link(path)

    def public_link(self, path):
        result = self._request("sharing/create_shared_link_with_settings", {
            "path": path, "settings": {"requested_visibility": "public"}}, allow_conflict=True)
        if result is None:
            result = self._request("sharing/list_shared_links", {"path": path, "direct_only": True})
            links = result.get("links", [])
            while result.get("has_more"):
                result = self._request("sharing/list_shared_links", {"cursor": result["cursor"]})
                links.extend(result.get("links", []))
            result = next((link for link in links if link.get("path_lower") == path.lower()
                           and link.get("link_permissions", {}).get("resolved_visibility", {}).get(".tag") == "public"), None)
        if not result or result.get("link_permissions", {}).get("resolved_visibility", {}).get(".tag") != "public":
            raise ValueError("Dropbox не разрешил публичную ссылку. Проверьте настройки доступа.")
        parsed = urlparse(result["url"])
        query = dict(parse_qsl(parsed.query))
        query.pop("dl", None)
        query["raw"] = "1"
        return urlunparse(parsed._replace(query=urlencode(query)))

    def close(self):
        self.session.close()
