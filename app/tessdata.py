"""OCR-Sprachen nachladen (08.12.2026): Admins holen jede Tesseract-Sprache per Klick, ohne Image-Update.

Herkunft: die offiziellen „tessdata_fast“-Dateien, Stand 4.1.0 – genau die, die Debian als tesseract-ocr-<lang> ausliefert
(geprüft: deu.traineddata ist bitgleich). Jede Datei wird gegen Größe und Git-Blob-Hash aus CATALOG geprüft; Namen
außerhalb des Katalogs werden nie zu URL oder Pfad.

Tesseract liest nur einen Datenordner. Sobald eine Sprache nachgeladen ist, entsteht darum DATA_DIR/tessdata mit
Verknüpfungen auf alles aus dem Systemordner (Sprachen, osd für --rotate-pages, configs, pdf.ttf) plus den geladenen
Dateien, und tool_env() setzt TESSDATA_PREFIX darauf. Ohne nachgeladene Sprache – oder wenn der Betreiber
TESSDATA_PREFIX selbst gesetzt hat – bleibt alles wie vorher.
"""
import hashlib
import logging
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

import httpx

from . import config

log = logging.getLogger(__name__)

SOURCE = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/{code}.traineddata"
SOURCE_NAME = "github.com/tesseract-ocr/tessdata_fast (4.1.0)"

# code: (Größe in Bytes, Git-Blob-SHA1) – aus dem Git-Baum von tessdata_fast@4.1.0 (ohne osd, equ, script/)
CATALOG: dict[str, tuple[int, str]] = {
    "afr": (2652786, "09e69cf5478cd6a0fb3ec5e7e7fa95a04f5cafb3"),
    "amh": (5470094, "7a302b2bf6306c34177f594e0824eafc48906965"),
    "ara": (1432056, "c8d129c67821c1592cac46836686b057ecc203dc"),
    "asm": (2045427, "086035c6eacd5788c1f06d58c250023cee2aeb28"),
    "aze": (3524799, "27bc73edf08e5e5f0c3e43c315c5c6d965c2f075"),
    "aze_cyrl": (1943672, "e2b1b953a5b8db9247c6ddfcb58f062dc0b3b574"),
    "bel": (3692098, "65d83dad535f876de31847f5fa2ff1bdd57c7bab"),
    "ben": (855841, "7e9054d1de309714009a85555f5276168d41af9c"),
    "bod": (1966440, "7bb5029466eaef46aad59fc23b96648df0e4f176"),
    "bos": (2498242, "95bed5c32e3759347db0471569303f06e3485f42"),
    "bre": (6335007, "c01691329561938fb7d491ea7611c591202952dd"),
    "bul": (1675212, "1e65588d127d918ef3ba95b785b446f15827d60f"),
    "cat": (1146012, "3fcd350dd2bb76503de90249111fff4e3c6aa0f0"),
    "ceb": (716214, "5a1b96928e54b175db96f00d2aa84b5878d301b9"),
    "ces": (3795684, "dd6fc79a62f9fcd1c7c6da06b31bb4fdb10dc173"),
    "chi_sim": (2469156, "388bac276d033d06e5ed5ba7a7ad14ae58f97dab"),
    "chi_sim_vert": (1927902, "f9898e91068a9d04bcacf6d2a244da40e9f30c0c"),
    "chi_tra": (2366642, "1955cd8b8d076b898616e9c2c1ace65b43105356"),
    "chi_tra_vert": (1824756, "94bc5dbd7fa25dd89ac9c5bd18f3fc6d8409aa0e"),
    "chr": (374944, "e0799a2b888466e5bc2ca60f1f2fb4a7ff4c6990"),
    "cos": (2299099, "3105b7fb0cd6c26f4fb144ec5d594430e88927cb"),
    "cym": (2208919, "900cf17f74514934f87e9a8df3b29cb16b5606fe"),
    "dan": (2580059, "85501b582937493f9ae6a64ccd0a6bb0a2ea33d5"),
    "deu": (1525436, "97ed7b2b60f2771c07040660ef0f6daf596dc7bf"),
    "div": (1774535, "53b46df7d6ae94f75913d6377182867ea09d950b"),
    "dzo": (449596, "3c31175be56ab4db42af614f384ea52ce949082c"),
    "ell": (1419514, "ed98ae1a88d84414da316e6eeab3232f2c68639b"),
    "eng": (4113088, "bbef4675053b5b468cdb477053e28b1c698ba08e"),
    "enm": (3101551, "e49b5b86da60f2e728ff2b7f4357692ac32b6a6d"),
    "epo": (4728393, "235fc67adf52f43d34b409d44d426d560aefc8e3"),
    "est": (4458101, "a2b52c3388358e6dfc4eb8d64d8fc6afbb3630ea"),
    "eus": (5175921, "6247f975443ec82c219c39e0b5ea76b4833c82fe"),
    "fao": (3439772, "1b845e73759785908aef57161ae4c86a70cce622"),
    "fas": (431500, "1a17ee02076107e73abd15d2038389150c8f824f"),
    "fil": (1841715, "785f80decce6ddb6b50bd99f4840414359c806ff"),
    "fin": (7865732, "73f92402f1891b9066e0e145f245145a2402105c"),
    "fra": (1130365, "d9e2b2160be0d1ca3b8f1bf2730fae476ef3b4a6"),
    "frk": (6423052, "11a641044a93413454f75fbb8e05b085bd0b9d8d"),
    "frm": (2024948, "ed06039efef821b78f22c86abb6c5aea7f02461e"),
    "fry": (1906018, "17199d2c33e201d6ad4003a6c86db5f8f273ddc1"),
    "gla": (3068307, "e8bae7f1863dd1872ab7d2b2e7f319874c480e60"),
    "gle": (1181824, "a7abc7be9aadc862b31ab7c7bc672051cd0245fb"),
    "glg": (2554555, "7bc00b38f40f8de1575397f7d05387e5fbbacca4"),
    "grc": (2246328, "e94990006fc18e88ab120e7ca6681cc3b290269b"),
    "guj": (1418394, "151b9aad2945e3103118e5d36eee288f631d985a"),
    "hat": (1976902, "30d3baeaeef791781d782e58feb415b25921df3f"),
    "heb": (961404, "7356caf3cddc9c867fe6727e17726727b8284608"),
    "hin": (1122751, "a8f0aaec09378115b12a2c6287c57695d082aea2"),
    "hrv": (4103348, "6dd4f8638a58eb0663e8f9a80a355c505dcf01a6"),
    "hun": (5296273, "5d24fa8e922d6b57853dcb0cc490060c76643cab"),
    "hye": (3463717, "ec2e2f3adea785e8964b9771871c44349a6e1b40"),
    "iku": (2802266, "6eab87ffe818b5f89baa869c458cb0a6dbed6b2d"),
    "ind": (1122661, "3013f50cd2af9aceca00e865ed889144865f0848"),
    "isl": (2278973, "20d3bdf8cb8f2289a1f45aa9cdf4ddf2a22e7462"),
    "ita": (2701314, "edbffbe0e51892b240630b5eeabededa7e7c9c4f"),
    "ita_old": (3286123, "c8a2c3c3d8c82a2d953b0fc64b949c1aa0918c09"),
    "jav": (2982741, "3155b8184d50af28dbf8dcbd972e26b388ab1581"),
    "jpn": (2471260, "c4178f89991bde90b7fdc647e3e1901868423bd0"),
    "jpn_vert": (3037480, "43f38defe4b83588876d0d7a6dee928be1b73af0"),
    "kan": (3608331, "78252baeed24bcf327e62226c321c60242108a24"),
    "kat": (2524769, "1a3ae11fdd248891dd3fc74f156a0ce246ec1a15"),
    "kat_old": (423167, "f4ae5ab4b3fe4bb3226639d9b23fa71513a40ec8"),
    "kaz": (4734644, "f889e2b8ffd093d4f2dff8ffca2fa0b73296c028"),
    "khm": (1446926, "d466dc2a7e35bf90cb7b54364985703728398687"),
    "kir": (9928497, "3e04f2954f33dd021b95de4befffb68904d9e142"),
    "kmr": (3568615, "d1afefb7c5a67e273c6612aba77753021506b557"),
    "kor": (1677415, "60986d44497689f3abace0b148199476d93292e1"),
    "kor_vert": (1113715, "ea0a4963591f153a21c8f237de2a1c644b57f2b9"),
    "lao": (6386744, "10bd41ae9352889f85a489eb3183eb0cbebc2516"),
    "lat": (3187463, "30dab6a24339f262d1eb21a3ee272d16c46aeba3"),
    "lav": (2717247, "71d925c8b6c73980157fd0128412b46e6e8396b5"),
    "lit": (3154896, "af9e2b3cd6a65650206b7d89f1b93b51683b9692"),
    "ltz": (2606426, "c1ac5b922bbcad34b2654ba471c0a752c0397404"),
    "mal": (5275996, "70e96f02cbc2f26630225112cd323a7f0b6ccdf3"),
    "mar": (2118233, "79138fadcdb256ec7b59e3bf9df18bd5fb492bee"),
    "mkd": (1600188, "fb0b245fb9ec61696e818887a70d8413b2914905"),
    "mlt": (2308796, "4242f9cd016987f16feb06973e988eced9604787"),
    "mon": (2137042, "2ef212c519edc66ff2508f48dbe1bb836a4ea274"),
    "mri": (862973, "eab6b1a98e4b6ed510d6443a5e3d14519da3b338"),
    "msa": (1747801, "f0e2b8bef0a681f09baac99a418529205ee80201"),
    "mya": (4640561, "cf28ddca604dc7f46bc34f2f4c6a193a0706c03b"),
    "nep": (1002911, "948e365b55f9fe8179dde2ff0134feffb210496e"),
    "nld": (6050296, "53ce95a9c2488a9a0228939944a184157373d0ae"),
    "nor": (3610079, "9209df2c9904c127437c07e16c287cdefd024e7c"),
    "oci": (6322087, "4017d4405b09333f22a3de2a4d30cf009bdb4a9b"),
    "ori": (1480066, "ae0f9ed13d5c9ad4a4de57c7266c434b83a9f583"),
    "pan": (497721, "d4f00533a6c76ce4045aa6ad40b39f47eeaa333f"),
    "pol": (4765518, "2382f568f0ce0c4c0a7f4380a291255514e5e97f"),
    "por": (1982756, "e9f373e95c66b4bf557c263721ef31f78e5bc301"),
    "pus": (1772087, "220cdf92efdc76a227439c0b8734196af9743b98"),
    "que": (5026336, "d80c1f308973b3129183843759f23fdcb1c5c2be"),
    "ron": (2376323, "04cd2bc7b471431354e9446e973f3472f442e189"),
    "rus": (3861738, "b146cb2263acbc6383f8e92ea0ce759537687bb8"),
    "san": (12404677, "3df043f3247fd41a21ac47c3b199bc87643e984b"),
    "sin": (1727413, "d0c8584e78c44666efcd7fbd47940a8a1121550d"),
    "slk": (4427661, "ca99e3e82f69a0e16b48cdfec3c4e706758269f2"),
    "slv": (3003829, "835954e891897d3c8b63db48cb5c2712ef2e6b11"),
    "snd": (1694035, "1ef6548d22977dc1f236be879dce3a62ac6a47ed"),
    "spa": (2294433, "72e901f13ca52cfe34cf239a368b9ed3c0ddaf26"),
    "spa_old": (2894755, "42b281f55736b2f714598accfc2a78f409db1f0c"),
    "sqi": (1874705, "9624fbf33452a95dd5a0a3a93fe9876108104895"),
    "srp": (2149931, "530fb4b1cb27f369bbee7eb0add89bfd73d6f15c"),
    "srp_latn": (3281787, "5f81e591adad58a179a2d371aacccaf0801f93a2"),
    "sun": (1369500, "894891425c1fe302ce1d8f115a3c00967c6c2832"),
    "swa": (2167651, "633d73b35869600452eec58dcd9036cc702c3e48"),
    "swe": (4167034, "684e1fa66e4a55b983febf5f9ed04f26ad946e59"),
    "syr": (2207208, "462aefc8a1485ae4c38db82f7f50fd105bf30195"),
    "tam": (3237963, "fa1793d68f9aba8bf191e8ff1036e2271d288e44"),
    "tat": (1072896, "9485ca27d48bb161a47584f8381420462ef6fa27"),
    "tel": (2769654, "ee8a33b0f658fc75b8cbfe8c10413eac4f41e6ad"),
    "tgk": (2602685, "044766728ce9cb2cc73976175b970a4cea9a870a"),
    "tha": (1072600, "ea28de3985668cac00d261c5b91f023ea66e19cd"),
    "tir": (378822, "55e62eb0297e07360db5e9dc5dd86aab8e0a1e9c"),
    "ton": (947249, "9eff0fd002798089f5f7d8307be968a36f1ce433"),
    "tur": (4550554, "1f0b331ef29f50ceb7c44da58e38c7ec42314d0a"),
    "uig": (2794272, "36124d6b0ed1c2654a13551203c25b44b4013978"),
    "ukr": (3825102, "d02cf90b2911a3da66dac6ae380bcefb18dd7663"),
    "urd": (1398718, "715a159d4abea25294c82971be28be215b3d1c4a"),
    "uzb": (6470703, "109abc765273b2c9eabd55781f0a619320c80007"),
    "uzb_cyrl": (1563501, "c2ff8b9c282a9712b5f24970927377bc18dea7cf"),
    "vie": (531275, "e54a5912fb634c581c4a45ae9f37cbc021ec7140"),
    "yid": (545606, "6349588bbabf99f8a812e8231c98c015ea7b60c6"),
    "yor": (963400, "3e0cd582f65f17844039173057dfc015bf19f61d"),
}

_lock = threading.Lock()
_install_lock = threading.Lock()   # nie zwei Downloads gleichzeitig (gleiche .tmp-Datei)
_ready: bool | None = None          # None = noch nicht zusammengestellt
_system: str | None = None


class Unavailable(Exception):
    """Nachladen geht hier nicht (z. B. TESSDATA_PREFIX vom Betreiber gesetzt, tesseract fehlt, kein Netz)."""


def user_dir() -> Path:
    return config.DATA_DIR / "tessdata"


def managed() -> bool:
    """Wir verwalten den Datenordner nur, wenn der Betreiber TESSDATA_PREFIX nicht selbst gesetzt hat."""
    own = os.environ.get("TESSDATA_PREFIX")
    return not own or Path(own) == user_dir()


def system_dir() -> Path | None:
    """Der eingebaute Tesseract-Datenordner – aus der ersten Zeile von `tesseract --list-langs` ohne unseren Ordner."""
    global _system
    if _system is None:
        env = {k: v for k, v in os.environ.items() if k != "TESSDATA_PREFIX"}
        try:
            out = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=20, env=env)
            m = re.search(r'"([^"]+)"', (out.stdout or out.stderr).splitlines()[0] if (out.stdout or out.stderr) else "")
            _system = m.group(1) if m else ""
        except (OSError, subprocess.SubprocessError):
            _system = ""
    return Path(_system) if _system else None


def downloaded() -> list[str]:
    d = user_dir()
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.traineddata")
                  if p.stem in CATALOG and p.is_file() and not p.is_symlink())


def assemble() -> bool:
    """Den gemeinsamen Ordner (neu) verknüpfen; True, wenn TESSDATA_PREFIX darauf zeigen darf."""
    global _ready
    with _lock:
        _ready = _assemble()
        return _ready


def _assemble() -> bool:
    d = user_dir()
    if not managed() or not d.is_dir():
        return False
    own = set(downloaded())
    for p in d.iterdir():                       # alte Verknüpfungen weg – der Systemordner kann sich ändern
        if p.is_symlink():
            p.unlink()
    if not own:
        return False
    src = system_dir()
    if not src or not src.is_dir():
        log.warning("Tesseract-Datenordner nicht gefunden – nachgeladene OCR-Sprachen bleiben ungenutzt")
        return False
    for p in src.iterdir():
        target = d / p.name
        if target.exists():                     # selbst geladene Datei oder (Fallback) frühere Kopie
            if p.suffix == ".traineddata" and p.stem in own:
                continue
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
        try:
            target.symlink_to(p)
        except OSError:
            (shutil.copytree if p.is_dir() else shutil.copy2)(p, target)
    return True


def prefix() -> str | None:
    """Wert für TESSDATA_PREFIX – oder None, dann bleibt Tesseract bei seinem eingebauten Ordner."""
    if _ready is None:
        assemble()
    return str(user_dir()) if _ready else None


def _blob_sha(path: Path) -> str:
    h = hashlib.sha1(f"blob {path.stat().st_size}\0".encode())
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def install(code: str) -> None:
    """Eine Sprache aus CATALOG laden, prüfen und einhängen. ValueError: unbekannt; Unavailable: geht hier nicht."""
    if code not in CATALOG:
        raise ValueError(code)
    if not managed():
        raise Unavailable("TESSDATA_PREFIX ist auf dem Server fest eingestellt – Sprachen dort von Hand ablegen.")
    if not system_dir():
        raise Unavailable("Tesseract ist auf dem Server nicht installiert.")
    with _install_lock:
        _download(code)
    log.info("OCR-Sprache %s nachgeladen", code)
    assemble()


def _client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(30, read=120), follow_redirects=True)


def _download(code: str) -> None:
    size, sha = CATALOG[code]
    d = user_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{code}.traineddata.tmp"
    try:
        with _client() as c, c.stream("GET", SOURCE.format(code=code)) as r:
            r.raise_for_status()
            got = 0
            with open(tmp, "wb") as f:
                for chunk in r.iter_bytes():
                    got += len(chunk)
                    if got > size:
                        raise Unavailable("Die geladene Datei ist größer als erwartet – abgebrochen.")
                    f.write(chunk)
        if tmp.stat().st_size != size or _blob_sha(tmp) != sha:
            raise Unavailable("Die geladene Datei stimmt nicht mit der Prüfsumme überein – abgebrochen.")
        tmp.replace(d / f"{code}.traineddata")
    except httpx.HTTPError as e:
        log.warning("OCR-Sprache %s nicht geladen: %s", code, type(e).__name__)
        raise Unavailable("Der Server erreicht GitHub nicht – ist er mit dem Internet verbunden?") from e
    finally:
        tmp.unlink(missing_ok=True)


def remove(code: str) -> bool:
    """Eine nachgeladene Sprache löschen; eingebaute bleiben. True, wenn etwas gelöscht wurde."""
    if code not in downloaded():
        return False
    (user_dir() / f"{code}.traineddata").unlink(missing_ok=True)
    log.info("OCR-Sprache %s entfernt", code)
    assemble()
    return True
