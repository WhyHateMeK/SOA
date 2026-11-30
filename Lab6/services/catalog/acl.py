"""Anti-Corruption Layer між зовнішньою базою wger та моделлю Exercise Catalog.

wger має власну модель: категорії Abs/Arms/Back/Calves/Cardio/Chest/Legs/Shoulders,
переклади назв за мовами, м'язи та обладнання в окремих структурах. ACL:
  * ізолює HTTP-клієнт wger (і має офлайн-знімок на випадок недоступності);
  * перекладає категорію wger у категорію системи за таблицею category_mapping;
  * додає доменне правило: вправа з "stretch" у назві -> «Розтяжка» (у wger такої категорії немає).
Решта коду Catalog Service працює лише з власною моделлю ExerciseDraft.
"""
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from common.log import get_logger

log = get_logger()
WGER_URL = os.getenv("WGER_URL", "https://wger.de/api/v2")
WGER_MODE = os.getenv("WGER_MODE", "auto")
FIXTURE = Path(__file__).with_name("wger_fixture.json")
ENGLISH = 2

@dataclass
class ExerciseDraft:
    name: str
    category_code: str
    muscle_groups: list[str]
    equipment: list[str]
    external_id: str
    source: str = "wger"

_CACHE: dict = {"at": 0.0, "items": []}
CACHE_TTL = 3600
MAX_PAGES = 12

class WgerAcl:
    def __init__(self, mapping: dict[str, str]):
        self.mapping = mapping

    async def _load_online(self) -> list[dict]:
        """wger віддає вправи сторінками (limit/next), тому читаємо всі сторінки й кешуємо на годину."""
        if _CACHE["items"] and time.time() - _CACHE["at"] < CACHE_TTL:
            return _CACHE["items"]
        items: list[dict] = []
        url, params = f"{WGER_URL}/exerciseinfo/", {"limit": 200, "language": ENGLISH}
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as c:
            for _ in range(MAX_PAGES):
                r = await c.get(url, params=params)
                r.raise_for_status()
                data = r.json()
                items += data.get("results", [])
                url, params = data.get("next"), None
                if not url:
                    break
        _CACHE.update(at=time.time(), items=items)
        return items

    async def _fetch_online(self, term: str) -> list[dict]:
        items = await self._load_online()
        return [i for i in items if term.lower() in self._name(i).lower()]

    def _fetch_offline(self, term: str) -> list[dict]:
        items = json.loads(FIXTURE.read_text(encoding="utf-8"))["results"]
        return [i for i in items if term.lower() in self._name(i).lower()]

    @staticmethod
    def _name(item: dict) -> str:
        for t in item.get("translations", []):
            if t.get("language") == ENGLISH:
                return t.get("name", "")
        return item.get("name", "")

    def translate(self, item: dict) -> ExerciseDraft:
        name = self._name(item)
        wger_cat = (item.get("category") or {}).get("name", "")
        code = self.mapping.get(wger_cat, "other")
        if "stretch" in name.lower():
            code = "stretching"
        return ExerciseDraft(
            name=name,
            category_code=code,
            muscle_groups=[m.get("name_en") or m.get("name", "") for m in item.get("muscles", [])],
            equipment=[e.get("name", "") for e in item.get("equipment", [])],
            external_id=str(item["id"]),
        )

    async def search(self, term: str) -> tuple[list[ExerciseDraft], str]:
        if WGER_MODE != "offline":
            try:
                items = await self._fetch_online(term)
                if items:
                    return [self.translate(i) for i in items], "wger-online"
                log.info("wger: за запитом %r нічого не знайдено онлайн, беремо знімок", term)
            except Exception as e:
                if WGER_MODE == "online":
                    raise
                log.warning("wger unavailable (%s), using offline snapshot", e.__class__.__name__)
        return [self.translate(i) for i in self._fetch_offline(term)], "wger-offline-snapshot"
