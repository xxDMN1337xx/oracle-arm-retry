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
    "interval_seconds": 120,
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
            "interval_seconds": 120,
        }
        missing = [k for k in ("tenancy_ocid", "user_ocid", "fingerprint") if not cfg.get(k)]
        key_path = resolve_path(str(cfg.get("key_file", "oci_api_key.pem")))
        if not key_path.exists():
            missing.append(f"key_file ({key_path})")
        if not (cfg["ssh_public_key"] or cfg["ssh_public_key_file"]):
            missing.append("OCI_SSH_PUBLIC_KEY")
        if missing:
            print("Не заданы переменные окружения/secrets: " + ", ".join(missing))
            return None
        cfg["_key_path"] = str(key_path)
        return cfg

    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text(json.dumps(TEMPLATE, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print("Создан шаблон настроек:", CONFIG_PATH)
        print("Заполните его (user_ocid, tenancy_ocid, fingerprint, ключи) и запустите скрипт снова.")
        return None

    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        print(f"Не удалось прочитать {CONFIG_PATH}: {exc}")
        return None

    placeholders = []
    for key in ("tenancy_ocid", "user_ocid", "fingerprint"):
        val = str(cfg.get(key, ""))
        if not val or "xxxx" in val.lower():
            placeholders.append(key)

    key_path = resolve_path(str(cfg.get("key_file", "oci_api_key.pem")))
    if not key_path.exists():
        placeholders.append(f"key_file ({key_path})")

    if placeholders:
        print("Заполните в config.json:", ", ".join(placeholders))
        return None

    cfg["_key_path"] = str(key_path)
    return cfg


def resolve_ssh_key(cfg: dict) -> str | None:
    inline = str(cfg.get("ssh_public_key", "") or "").strip()
    if inline:
        return inline

    pub_file = str(cfg.get("ssh_public_key_file", "") or "").strip()
    if not pub_file:
        return None

    path = resolve_path(pub_file)
    if not path.exists():
        print(f"Не найден публичный SSH-ключ: {path}")
        print("Скопируйте туда файл .pub (например, ssh-key-2026-12-22.pub) или впишите ключ в config.json -> ssh_public_key")
        return None

    key = path.read_text(encoding="utf-8-sig").strip()
    if not key:
        print(f"Файл публичного ключа пуст: {path}")
        return None
    return key


def main() -> int:
    try:
        import oci
    except ImportError:
        print("Не установлен Oracle SDK. Выполните:  python -m pip install oci")
        return 1

    cfg = load_config()
    if cfg is None:
        return 1

    ssh_pub = resolve_ssh_key(cfg)
    if not ssh_pub:
        return 1

    sdk_config = {
        "user": cfg["user_ocid"],
        "key_file": cfg["_key_path"],
        "fingerprint": cfg["fingerprint"],
        "tenancy": cfg["tenancy_ocid"],
        "region": cfg.get("region", "eu-frankfurt-1"),
    }

    compartment_id = str(cfg.get("compartment_ocid", "") or "").strip() or cfg["tenancy_ocid"]
    once = "--once" in sys.argv[1:] or os.environ.get("OCI_ONCE", "").lower() in ("1", "true", "yes")
    interval = max(15, int(cfg.get("interval_seconds", 120)))
    display_name = str(cfg.get("display_name", "tgbot-arm") or "tgbot-arm")
    boot_gb = int(cfg.get("boot_volume_gb", 50) or 50)
    shape_configs = cfg.get("shape_configs") or [[2, 12], [1, 6]]

    try:
        identity = oci.identity.IdentityClient(sdk_config)
        compute = oci.core.ComputeClient(sdk_config)
        network = oci.core.VirtualNetworkClient(sdk_config)

        # 0. Если инстанс с таким display_name уже есть - ничего не создаём
        existing = [
            i for i in compute.list_instances(compartment_id, display_name=display_name).data
            if (i.lifecycle_state or "").upper() not in ("TERMINATED", "TERMINATING")
        ]
        if existing:
            inst0 = existing[0]
            log(f"Инстанс '{display_name}' уже существует: {inst0.id} ({inst0.lifecycle_state}) - создавать ничего не нужно.")
            write_summary(f"## Oracle ARM\n\nИнстанс `{display_name}` уже существует: `{inst0.id}` ({inst0.lifecycle_state}).")
            return 0

        # 1. Availability domains
        ads = [ad.name for ad in identity.list_availability_domains(cfg["tenancy_ocid"]).data]
        ads.sort()
        if not ads:
            print("Не удалось получить список availability domains.")
            return 1
        log("Availability domains: " + ", ".join(ads))

        # 2. Подсеть (public subnet из VCN vcn-tgbot)
        subnet_id = str(cfg.get("subnet_ocid", "") or "").strip()
        if not subnet_id:
            subnet_name = str(cfg.get("subnet_name", "") or "").strip()
            subnets = network.list_subnets(compartment_id).data
            chosen = [s for s in subnets if s.display_name == subnet_name]
            if not chosen:
                chosen = [s for s in subnets if "public" in (s.display_name or "").lower()]
            if not chosen and len(subnets) == 1:
                chosen = subnets
            if not chosen:
                print("Не найдена публичная подсеть. Доступные подсети:")
                for s in subnets:
                    print("  -", s.display_name, "|", s.id)
                print("Впишите нужный OCID в config.json -> subnet_ocid")
                return 1
            subnet_id = chosen[0].id
            log(f"Подсеть: {chosen[0].display_name}")
        else:
            log("Подсеть: используется subnet_ocid из config.json")

        # 3. Образ Ubuntu 24.04 Minimal aarch64 (или другой 24.04 aarch64)
        images = compute.list_images(compartment_id, shape="VM.Standard.A1.Flex").data

        def pick_image(images_list):
            candidates = []
            for img in images_list:
                name = (img.display_name or "").lower()
                if "24.04" in name and "aarch64" in name:
                    candidates.append(img)
            if not candidates:
                for img in images_list:
                    name = (img.display_name or "").lower()
                    if "24.04" in name and "minimal" in name and "aarch64" in name:
                        candidates.append(img)
            if not candidates:
                return None
            minimal = [img for img in candidates if "minimal" in (img.display_name or "").lower()]
            pool = minimal or candidates

            def sort_key(img):
                tc = getattr(img, "time_created", None)
                if isinstance(tc, str):
                    return tc
                if isinstance(tc, datetime):
                    return tc.replace(tzinfo=timezone.utc).isoformat()
                return ""

            pool.sort(key=sort_key)
            return pool[-1]

        image = pick_image(images)
        if image is None:
            print("Не найден образ Ubuntu 24.04 aarch64. Доступные образы для A1:")
            for img in images[:40]:
                print("  -", img.display_name, "|", img.id)
            return 1
        log(f"Образ: {image.display_name}")

        log(f"Регион: {sdk_config['region']} | конфигурации: " + ", ".join(f"{o} OCPU/{m} GB" for o, m in shape_configs))
        log(f"Интервал между попытками: {interval} сек. Остановить: Ctrl+C")

        attempt = 0
        while True:
            attempt += 1
            for ocpus, mem_gb in shape_configs:
                for ad in ads:
                    try:
                        details = oci.core.models.LaunchInstanceDetails(
                            availability_domain=ad,
                            compartment_id=compartment_id,
                            display_name=display_name,
                            shape="VM.Standard.A1.Flex",
                            shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
                                ocpus=float(ocpus),
                                memory_in_gbs=float(mem_gb),
                            ),
                            source_details=oci.core.models.InstanceSourceViaImageDetails(
                                image_id=image.id,
                                boot_volume_size_in_gbs=boot_gb,
                            ),
                            create_vnic_details=oci.core.models.CreateVnicDetails(
                                subnet_id=subnet_id,
                                assign_public_ip=True,
                            ),
                            metadata={"ssh_authorized_keys": ssh_pub},
                        )
                        response = compute.launch_instance(details)
                        inst = response.data
                        log("УСПЕХ! Инстанс создаётся:")
                        log(f"  display_name: {inst.display_name}")
                        log(f"  OCID: {inst.id}")
                        log(f"  AD: {ad}, {ocpus} OCPU / {mem_gb} GB")
                        log("Статус смотрите в Console -> Compute -> Instances (через 1-2 мин будет RUNNING).")
                        RESULT_PATH.write_text(
                            json.dumps(
                                {
                                    "id": inst.id,
                                    "display_name": inst.display_name,
                                    "availability_domain": ad,
                                    "ocpus": ocpus,
                                    "memory_gb": mem_gb,
                                    "region": sdk_config["region"],
                                    "image": image.display_name,
                                },
                                indent=2,
                                ensure_ascii=False,
                            )
                            + "\n",
                            encoding="utf-8",
                        )
                        log(f"Сохранено в {RESULT_PATH}")
                        write_summary(
                            f"## Oracle ARM\n\n**УСПЕХ!** Инстанс `{inst.display_name}` создаётся.\n\n"
                            f"- OCID: `{inst.id}`\n- AD: `{ad}`, {ocpus} OCPU / {mem_gb} GB\n- Region: `{sdk_config['region']}`"
                        )
                        return 0
                    except oci.exceptions.ServiceError as exc:
                        code = str(getattr(exc, "code", "") or "")
                        msg = str(getattr(exc, "message", "") or exc)
                        status = getattr(exc, "status", None)
                        short = msg.replace("\n", " ")[:220]
                        log(f"попытка {attempt}: {ocpus}/{mem_gb} {ad} -> {code or status}: {short}")

                        txt = (code + " " + msg).lower()
                        if "capacity" in txt or code in ("LimitExceeded", "InternalError") or status == 500:
                            time.sleep(15)
                            continue
                        if status == 429 or "toomanyrequests" in txt:
                            log("Слишком много запросов, пауза 60 сек...")
                            time.sleep(120)
                            continue
                        if code in ("NotAuthenticated", "NotAuthorizedOrNotFound", "InvalidParameter"):
                            log("Похоже на ошибку в config.json (OCID/отпечаток/ключ/подсеть). Проверьте настройки.")
                            return 2
                    except Exception as exc:  # сеть, таймаут и т.п.
                        log(f"попытка {attempt}: {ocpus}/{mem_gb} {ad} -> ошибка: {exc}")
                        time.sleep(5)
                        continue

            if once:
                log("Свободной ёмкости нет (разовый запуск завершён).")
                write_summary("## Oracle ARM\n\nСвободной ёмкости нет, попробуем в следующий запуск.")
                return 0

            log(f"Свободной ёмкости нет. Ждём {interval} сек и пробуем снова...")
            try:
                time.sleep(interval)
            except KeyboardInterrupt:
                log("Остановлено пользователем.")
                return 0

    except KeyboardInterrupt:
        log("Остановлено пользователем.")
        return 0
    except oci.exceptions.ServiceError as exc:
        print(f"Ошибка OCI: {getattr(exc, 'code', '')} - {getattr(exc, 'message', exc)}")
        return 2
    except Exception:
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(main())
