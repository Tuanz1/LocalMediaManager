from .base import BaseScraper
from .netease import NeteaseScraper
from .qq import QQMusicScraper
from .migu import MiguScraper

PROVIDERS = {
    "netease": NeteaseScraper,
    "qq": QQMusicScraper,
    "migu": MiguScraper,
}


def get_scraper(name):
    cls = PROVIDERS.get(name)
    if not cls:
        raise ValueError(f"unknown provider: {name}")
    return cls()


def list_providers():
    return [
        {"id": key, "label": cls.label}
        for key, cls in PROVIDERS.items()
    ]
