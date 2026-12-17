"""Registre des sources. Chaque module expose NAME, search(...) et fetch_detail(...)."""
from . import jobup, linkedin, swissdevjobs

SOURCES = {m.NAME: m for m in (jobup, linkedin, swissdevjobs)}
SOURCE_LABELS = {"jobup": "jobup.ch / jobs.ch", "linkedin": "LinkedIn", "swissdevjobs": "swissdevjobs.ch"}
