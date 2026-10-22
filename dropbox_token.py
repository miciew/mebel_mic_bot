import os
import json
import secrets
from urllib.parse import urlencode

import requests
from dotenv import load_dotenv

load_dotenv()

APP_KEY = os.environ["DROPBOX_APP_KEY"]
APP_SECRET = os.environ["DROPBOX_APP_SECRET"]

state = secrets.token_urlsafe(32)

params = {
    "client_id": APP_KEY,
    "response_type": "code",
    "token_access_type": "offline",
    "force_reapprove": "true",
    "state": state,
}

url = "https://www.dropbox.com/oauth2/authorize?" + urlencode(params)

print("Откройте ссылку в браузере:\n")
print(url)
print("\nПосле авторизации скопируйте код и вставьте его сюда.")

code = input("Authorization code: ").strip()

token_response = requests.post(
    "https://api.dropbox.com/oauth2/token",
    data={
        "code": code,
        "grant_type": "authorization_code",
        "client_id": APP_KEY,
        "client_secret": APP_SECRET,
    },
    timeout=30,
)

token_response.raise_for_status()
tokens = token_response.json()

with open("tokens.json", "w", encoding="utf-8") as file:
    json.dump(tokens, file, indent=2)

print("\nАвторизация завершена.")
print("Refresh token сохранён в tokens.json")
import os
import json
import secrets
from urllib.parse import urlencode

import requests
from dotenv import load_dotenv

load_dotenv()

APP_KEY = os.environ["DROPBOX_APP_KEY"]
APP_SECRET = os.environ["DROPBOX_APP_SECRET"]

state = secrets.token_urlsafe(32)

params = {
    "client_id": APP_KEY,
    "response_type": "code",
    "token_access_type": "offline",
    "state": state,
}

url = "https://www.dropbox.com/oauth2/authorize?" + urlencode(params)

print("Откройте ссылку в браузере:\n")
print(url)
print("\nПосле авторизации скопируйте код и вставьте его сюда.")

code = input("Authorization code: ").strip()

token_response = requests.post(
    "https://api.dropbox.com/oauth2/token",
    data={
        "code": code,
        "grant_type": "authorization_code",
        "client_id": APP_KEY,
        "client_secret": APP_SECRET,
    },
    timeout=30,
)

token_response.raise_for_status()
tokens = token_response.json()

with open("tokens.json", "w", encoding="utf-8") as file:
    json.dump(tokens, file, indent=2)

print("\nАвторизация завершена.")
print("Refresh token сохранён в tokens.json")