#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Oracle Cloud Always Free - авто-ретрай создания ARM-инстанса (VM.Standard.A1.Flex).

Что делает:
  * каждые N секунд пытается создать бесплатный ARM-инстанс в вашем домашнем регионе
    (все availability domains по очереди);
  * пробует конфигурации 2 OCPU / 12 GB, затем 1 OCPU / 6 GB;
  * при ошибке "Out of host capacity" просто ждёт и пробует снова;
  * как только инстанс создан - печатает его OCID и сохраняет в created_instance.txt.

Подготовка:
  1) pip install oci
  2) В консоли Oracle: профиль (справа сверху) -> My profile -> API keys ->
     Add API key -> Generate API key pair -> Download private key (сохранить как oci_api_key.pem
     рядом с этим скриптом) -> Add.
  3) Скопировать со страницы показанные значения user OCID, fingerprint, tenancy OCID.
  4) Первый запуск создаст рядом файл config.json - заполнить его и положить рядом
     публичный SSH-ключ (ssh_public_key.pub) или вписать его в config.json.
  5) Запустить:  python oracle_arm_retry.py
"""

import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIR / "config.json"
RESULT_PATH = SCRIPT_DIR / "created_instance.txt"

TEMPLATE = {
    "tenancy_ocid": "ocid1.tenancy.oc1..xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    "user_ocid": "ocid1.user.oc1..xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    "fingerprint": "xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx",
    "region": "eu-frankfurt-1",
    "key_file": "oci_api_key.pem",
    "compartment_ocid": "",
    "subnet_name": "public subnet-vcn-tgbot",
    "subnet_ocid": "",
    "ssh_public_key_file": "ssh_public_key.pub",
    "ssh_public_key": "",
    "display_name": "tgbot-arm",
    "boot_volume_gb": 50,
    "shape_configs": [[2, 12], [1, 6]],
    "interval_seconds": 30,
}


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def write_summary(md: str) -> None:
    """Пишет markdown в Summary GitHub Actions (если запущено там)."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(md + "\n")
    except Exception:
        pass


def resolve_path(value: str) -> Path:
    p = Path(value)
    if p.is_absolute():
        return p
    return (SCRIPT_DIR / p).resolve()


def load_config() -> dict | None:
    # GitHub Actions / CI: настройки берутся из переменных окружения (secrets)
    if os.environ.get("OCI_TENANCY_OCID") or os.environ.get("GITHUB_ACTIONS") == "true":
        cfg = {
            "tenancy_ocid": os.environ.get("OCI_TENANCY_OCID", ""),
            "user_ocid": os.environ.get("OCI_USER_OCID", ""),
            "fingerprint": os.environ.get("OCI_FINGERPRINT", ""),
            "region": os.environ.get("OCI_REGION") or "eu-frankfurt-1",
            "key_file": os.environ.get("OCI_KEY_FILE") or "oci_api_key.pem",
            "compartment_ocid": os.environ.get("OCI_COMPARTMENT_OCID", ""),
            "subnet_name": os.environ.get("OCI_SUBNET_NAME") or "public subnet-vcn-tgbot",
            "subnet_ocid": os.environ.get("OCI_SUBNET_OCID", ""),
            "ssh_public_key_file": os.environ.get("OCI_SSH_PUBLIC_KEY_FILE", ""),
            "ssh_public_key": os.environ.get("OCI_SSH_PUBLIC_KEY", ""),
            "display_name": os.environ.get("OCI_DISPLAY_NAME") or "tgbot-arm",
            "boot_volume_gb": os.environ.get("OCI_BOOT_VOLUME_GB") or "50",
            "shape_configs": [[2, 12], [1, 6]],
            "interval_seconds": 30,
