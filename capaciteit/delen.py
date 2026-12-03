"""
Delen met de maker (opt-in): gebruik, foutmeldingen en – apart – live meekijken.

Alles staat standaard UIT. De gebruiker zet elk onderdeel zelf aan in Instellingen → Delen met de maker,
en ziet daar letterlijk wat er verstuurd wordt. Uitzetten wist de gegevens ook op de centrale server.

- Een installatie krijgt een willekeurig nummer en geheim (in /data/delen.json). Geen IP, naam of adres.
- Elk bericht is ondertekend met HMAC-SHA256 met dat geheim, zodat niemand anders zich als deze
  installatie kan voordoen of haar gegevens kan wissen.
- Enkel Python-standaardbibliotheek.
"""
import collections
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
import traceback
import urllib.request

log = logging.getLogger("capaciteit")

GEBRUIK_ELKE_S = 6 * 3600
LIVE_ELKE_S = 60
FOUTEN_ELKE_S = 120
MAX_FOUTEN_PER_UUR = 30

# Wat uit teksten verdwijnt voor ze vertrekken: entiteiten, IP-adressen, URL's, e-mailadressen, tokens
_ENT = re.compile(r"\b(sensor|switch|number|select|climate|binary_sensor|button|light|input_\w+|device_tracker|"
                  r"notify|automation|script|water_heater|fan|cover|lock|media_player|person|zone)\.[\w-]+")
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_URL = re.compile(r"https?://\S+")
_MAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_LANG = re.compile(r"\b[A-Za-z0-9_\-]{32,}\b")


def schoonmaken(tekst):
    tekst = _URL.sub("<url>", str(tekst))
    tekst = _MAIL.sub("<e-mail>", tekst)
    tekst = _IP.sub("<ip>", tekst)
    tekst = _ENT.sub(lambda m: m.group(1) + ".<…>", tekst)
    tekst = _LANG.sub("<…>", tekst)
    return tekst[:600]


def merk_uit(entiteit):
    """Alleen bekende merknamen uit een entiteit halen – nooit de entiteit zelf."""
    e = str(entiteit or "").lower()
    for merk in ("alfen", "wallbox", "easee", "zaptec", "tesla", "ocpp", "go_e", "goe", "peblar", "abb", "smappee",
                 "huawei", "solaredge", "sma", "fronius", "growatt", "sungrow", "goodwe", "enphase", "victron",
                 "solax", "foxess", "deye", "homewizard", "p1", "dsmr", "shelly"):
        if merk in e:
            return merk
    if "batteries_" in e or "storage_state_of_capacity" in e or "power_meter_active_power" in e:
        return "huawei"  # namen van de Huawei Solar-integratie
    return "ander" if e else None


class FoutVanger(logging.Handler):
    """Verzamelt waarschuwingen en fouten (al opgeschoond), gegroepeerd per soort melding."""

    def __init__(self):
        super().__init__(level=logging.WARNING)
        # Let op: niet "self.lock" – die naam gebruikt logging.Handler zelf rond emit() (zou vastlopen)
        self.slot = threading.Lock()
        self.wacht = collections.OrderedDict()   # sleutel -> {tekst, niveau, aantal, eerst, laatst, plek}

    def emit(self, record):
        try:
            sleutel = f"{record.levelname}:{record.pathname.rsplit('/', 1)[-1]}:{record.lineno}:{record.msg}"
            tekst = schoonmaken(record.getMessage())
            plek = None
            if record.exc_info and record.exc_info[2]:
                stack = traceback.extract_tb(record.exc_info[2])[-4:]
                plek = " ← ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(stack))
                tekst += f" [{record.exc_info[0].__name__}]"
            nu = time.time()
            with self.slot:
                f = self.wacht.get(sleutel)
                if f:
                    f["aantal"] += 1
                    f["laatst"] = nu
                elif len(self.wacht) < 200:
                    self.wacht[sleutel] = {"niveau": record.levelname, "tekst": tekst, "plek": plek,
                                           "aantal": 1, "eerst": nu, "laatst": nu}
        except Exception:  # noqa: BLE001
            pass

    def ophalen(self, maximum):
        with self.slot:
            sleutels = list(self.wacht)[:maximum]
            return [self.wacht.pop(k) for k in sleutels]


class Delen:
    def __init__(self, url, pad, versie, regelaar):
        url = (url or "").strip().rstrip("/")
        # alleen versleuteld versturen (behalve naar een testserver op deze machine)
        if url and not (url.startswith("https://") or re.match(r"^http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)", url)):
            log.warning("Delen: %s is geen https-adres – delen staat uit", url)
            url = ""
        self.url = url
        self.pad = pad
        self.versie = versie
        self.r = regelaar
        self.vanger = FoutVanger()
        logging.getLogger().addHandler(self.vanger)
        self.lock = threading.Lock()
        self.laatst = {"gebruik": 0.0, "live": 0.0, "fouten": 0.0}
        self.verstuurd_uur = []
        self.status = {"gebruik": None, "fouten": None, "meekijken": None}   # laatste resultaat
        self.was_aan = {}
        self.te_wissen = []
        self.id, self.geheim = self._sleutel()

    @property
    def beschikbaar(self):
        return bool(self.url)

    # ---------------------------------------------------------------- identiteit
    def _sleutel(self):
        try:
            with open(self.pad) as f:
                d = json.load(f)
            if re.fullmatch(r"[0-9a-f]{16}", d.get("id", "")) and len(d.get("geheim", "")) >= 32:
                self.te_wissen = [x for x in d.get("te_wissen") or [] if x in ("gebruik", "fouten", "meekijken")]
                return d["id"], d["geheim"]
        except (OSError, ValueError):
            pass
        self.id, self.geheim = secrets.token_hex(8), secrets.token_hex(32)
        self._bewaar()
        return self.id, self.geheim

    def _bewaar(self):
        try:
            with open(self.pad + ".tmp", "w") as f:
                json.dump({"id": self.id, "geheim": self.geheim, "te_wissen": self.te_wissen}, f)
            os.chmod(self.pad + ".tmp", 0o600)
            os.replace(self.pad + ".tmp", self.pad)
        except OSError as e:
            log.info("Delen: sleutel bewaren mislukt: %s", e)

    # ---------------------------------------------------------------- inhoud
    def gebruik_inhoud(self):
        r, s = self.r, self.r.settings
        ent = getattr(r, "ent", {}) or {}
        lokaal = getattr(r.ha, "lokaal", None)
        return {
            "versie": self.versie,
            "soort": "addon" if getattr(r, "addon_slug", None) else "los",
            "taal": "nl",
            "onderdelen": {
                "laadpaal": bool(s.get("lp_entiteit_stroom")),
                "laadpaal_merk": merk_uit(s.get("lp_entiteit_stroom")),
                "laadpaal_vermogen_sensor": bool(s.get("lp_entiteit_vermogen")),
                "laadpaal_verbonden_sensor": bool(s.get("lp_entiteit_verbonden")),
                "fasen_wisselen": bool(s.get("lp_entiteit_fasen")),
                "wagens": len(s.get("voertuigen") or []),
                "batterij": bool(ent.get("entiteit_batterij")),
                "omvormer_merk": merk_uit(ent.get("entiteit_batterij") or ent.get("entiteit_net")),
                "huawei_rechtstreeks": bool(lokaal),
                "huawei_doorgeefluik": bool(getattr(lokaal, "proxy", None)),
                "netmeter_merk": merk_uit(ent.get("entiteit_net")),
                "zonnepanelen": bool(s.get("entiteit_pv")),
                "aircos": sum(1 for m in s.get("meetpunten") or [] if str(m.get("aan_entiteit") or "").startswith("climate.")),
                "verbruikers": len(s.get("verbruikers") or []),
                "meetpunten": len(s.get("meetpunten") or []),
                "taken": len(s.get("taken") or []),
                "gas": bool(s.get("entiteit_gas")),
                "mqtt": bool(getattr(r, "mqtt", None)),
                "pincode": bool(s.get("toegang_pin")),
            },
            "keuzes": {
                "lp_modus": s.get("lp_modus"),
                "bat_netladen": bool(s.get("bat_netladen")),
                "bat_bron": s.get("bat_bron"),
                "prijs_bron": s.get("prijs_bron"),
                "doel_w": s.get("doel_w"),
                "testmodus": bool(s.get("testmodus")),
                "beheer_actief": bool(s.get("actief")),
                "tabs_verborgen": list(s.get("tabs_verbergen") or []),
            },
        }

    def live_inhoud(self):
        st = {**self.r.status(), **self.r.analyse_status()}
        ins = dict(st.get("instellingen") or {})
        for k in ("notify_service", "notify_services", "gsm_filters", "toegang_pin"):
            ins.pop(k, None)
        st["instellingen"] = ins
        for k in ("addon", "meld_opties", "zoek_rapport"):
            st.pop(k, None)
        return st

    def voorbeeld(self):
        """Wat er met de huidige keuzes verstuurd zou worden (getoond in het dashboard)."""
        s = self.r.settings
        uit = {"installatie": self.id, "server": self.url or None}
        if s.get("deel_gebruik"):
            uit["gebruik"] = self.gebruik_inhoud()
        if s.get("deel_fouten"):
            with self.vanger.slot:
                uit["fouten_in_wachtrij"] = list(self.vanger.wacht.values())[:10]
        if s.get("deel_meekijken"):
            uit["meekijken"] = "elke minuut een kopie van je dashboard (zonder pincode en meldingsdiensten)"
        return uit

    # ---------------------------------------------------------------- versturen
    def _stuur(self, methode, pad, inhoud=None):
        lichaam = json.dumps({"id": self.id, "t": int(time.time()), **({"data": inhoud} if inhoud is not None else {})},
                             separators=(",", ":"), default=str).encode()
        sleutel = self._publiek()
        hand = hmac.new(sleutel.encode(), lichaam, hashlib.sha256).hexdigest()
        req = urllib.request.Request(self.url + pad, data=lichaam, method=methode, headers={
            "Content-Type": "application/json", "X-KM-Handtekening": hand, "X-KM-Sleutel": sleutel,
            "User-Agent": f"Kwartiermeester/{self.versie}"})
        with urllib.request.urlopen(req, timeout=15) as a:
            return a.status

    def _publiek(self):
        # Afgeleid van het geheim (dat zelf nooit vertrekt). De server bewaart bij het eerste bericht een hash
        # van deze sleutel en aanvaardt daarna alleen berichten met dezelfde sleutel en een geldige handtekening.
        return hashlib.sha256(("km-delen:" + self.geheim).encode()).hexdigest()

    def stap(self):
        if not self.url:
            return
        s, nu = self.r.settings, time.time()
        # Ingetrokken? Dan op de server wissen.
        for soort, sleutel in (("gebruik", "deel_gebruik"), ("fouten", "deel_fouten"), ("meekijken", "deel_meekijken")):
            aan = bool(s.get(sleutel))
            if self.was_aan.get(soort) and not aan:
                self._wis(soort)
            self.was_aan[soort] = aan
        if not any(self.was_aan.values()):
            self.vanger.ophalen(10_000)  # niets bewaren als niemand toestemming gaf
            return
        if s.get("deel_gebruik") and nu - self.laatst["gebruik"] > GEBRUIK_ELKE_S:
            self._probeer("gebruik", "POST", "/api/v1/gebruik", self.gebruik_inhoud)
        if s.get("deel_meekijken") and nu - self.laatst["live"] > LIVE_ELKE_S:
            self._probeer("meekijken", "POST", "/api/v1/live", self.live_inhoud, laatst="live")
        if s.get("deel_fouten") and nu - self.laatst["fouten"] > FOUTEN_ELKE_S:
            self.verstuurd_uur = [t for t in self.verstuurd_uur if nu - t < 3600]
            ruimte = MAX_FOUTEN_PER_UUR - len(self.verstuurd_uur)
            fouten = self.vanger.ophalen(max(ruimte, 0))
            self.laatst["fouten"] = nu
            if fouten:
                self.verstuurd_uur += [nu] * len(fouten)
                self._probeer("fouten", "POST", "/api/v1/fouten", lambda: {"versie": self.versie, "fouten": fouten})
        elif not s.get("deel_fouten"):
            self.vanger.ophalen(10_000)

    def _probeer(self, soort, methode, pad, inhoud, laatst=None):
        self.laatst[laatst or soort] = time.time()
        try:
            self._stuur(methode, pad, inhoud())
            self.status[soort] = {"ok": True, "t": int(time.time())}
        except Exception as e:  # noqa: BLE001
            # bewust geen log.warning: anders zou een onbereikbare server zelf een "fout" worden
            self.status[soort] = {"ok": False, "t": int(time.time()), "fout": schoonmaken(e)}
            log.info("Delen (%s) mislukt: %s", soort, schoonmaken(e))

    def _wis(self, soort):
        try:
            self._stuur("POST", "/api/v1/wissen", {"soort": soort})
            log.info("Delen: %s ingetrokken en gewist op de server", soort)
            self.status[soort] = None
        except Exception as e:  # noqa: BLE001
            log.info("Delen: wissen van %s mislukt (%s) – ik probeer het later opnieuw", soort, schoonmaken(e))
            if soort not in self.te_wissen:
                self.te_wissen.append(soort)
                self._bewaar()

    def lus(self, stop):
        self.was_aan = {"gebruik": bool(self.r.settings.get("deel_gebruik")),
                        "fouten": bool(self.r.settings.get("deel_fouten")),
                        "meekijken": bool(self.r.settings.get("deel_meekijken"))}
        while not stop.is_set():
            # achterstallig wissen (server was onbereikbaar toen iemand toestemming introk)
            for soort in list(self.te_wissen):
                if not self.url:
                    break
                try:
                    self._stuur("POST", "/api/v1/wissen", {"soort": soort})
                    self.te_wissen.remove(soort)
                    self._bewaar()
                except Exception:  # noqa: BLE001
                    break
            try:
                self.stap()
            except Exception as e:  # noqa: BLE001
                log.info("Delen: %s", schoonmaken(e))
            stop.wait(15)
