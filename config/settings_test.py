"""Ustawienia testów (IAP-70).

Zadania Celery wykonują się synchronicznie w procesie testów, bez brokera i workera.
``manage.py test`` wybiera ten moduł automatycznie, chyba że DJANGO_SETTINGS_MODULE
jest ustawione jawnie.
"""
from .settings import *  # noqa: F401,F403

CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_BROKER_URL = "memory://"
