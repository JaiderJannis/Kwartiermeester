"""
Lokale bronnen: toestellen die Kwartiermeester rechtstreeks uitleest en stuurt, zonder Home Assistant.

Elke bron doet zich voor als een stukje Home Assistant: ze heeft entiteiten (sensor./number.) met een
toestand in hetzelfde formaat als de HA-API, en ze voert dezelfde diensten uit (number.set_value,
huawei_solar.forcible_charge, …). Zo hoeft de regellogica niet te weten of een waarde uit Home Assistant
of rechtstreeks van het toestel komt.

Enkel Python-standaardbibliotheek.
"""
import hashlib
import hmac
import logging
import math
import secrets
import socket
import socketserver
import struct
import threading
import time

log = logging.getLogger("kwartiermeester")


class ModbusFout(RuntimeError):
    pass


class ModbusTCP:
    """Kleine Modbus TCP-client (functies 3, 6 en 16), thread-safe, met automatisch herverbinden."""

    def __init__(self, host, poort=502, unit=1, timeout=5.0, wacht_na_verbinden=1.0):
        self.host, self.poort, self.unit = host, int(poort), int(unit)
        self.timeout, self.wacht_na_verbinden = timeout, wacht_na_verbinden
        self.sock = None
        self.tid = 0
        self.lock = threading.RLock()
        self.generatie = 0          # +1 bij elke nieuwe verbinding (de proxy sluit dan zijn klanten)
        self.na_verbinden = None    # callback(wissel) meteen na verbinden, bv. inloggen

    def sluiten(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def _verbinden(self):
        if self.sock is None:
            self.sock = socket.create_connection((self.host, self.poort), timeout=self.timeout)
            self.sock.settimeout(self.timeout)
            self.generatie += 1
            if self.wacht_na_verbinden:
                time.sleep(self.wacht_na_verbinden)  # Huawei: SDongle/omvormer antwoordt niet meteen na verbinden
            if self.na_verbinden:
                try:
                    self.na_verbinden(self._wissel)
                except Exception as e:  # noqa: BLE001
                    log.warning("Huawei: na verbinden mislukt: %s", e)

    def _lees_exact(self, n):
        data = b""
        while len(data) < n:
            stuk = self.sock.recv(n - len(data))
            if not stuk:
                raise ConnectionError("verbinding gesloten door het toestel")
            data += stuk
        return data

    def _wissel(self, pdu, unit=None):
        """Eén vraag/antwoord op de open verbinding (zonder lock of herverbinden)."""
        self.tid = (self.tid + 1) & 0xFFFF
        self.sock.sendall(struct.pack(">HHHB", self.tid, 0, len(pdu) + 1, self.unit if unit is None else unit) + pdu)
        while True:
            tid, _proto, lengte, _unit = struct.unpack(">HHHB", self._lees_exact(7))
            antwoord = self._lees_exact(lengte - 1)
            if tid == self.tid:
                return antwoord  # oude antwoorden (na een time-out) overslaan

    def ruw(self, pdu, unit=None):
        """PDU doorgeven en het antwoord teruggeven zoals het is, ook een foutantwoord (voor de proxy)."""
        return self._vraag(pdu, unit, ruw=True)

    def _vraag(self, pdu, unit=None, ruw=False):
        with self.lock:
            for poging in range(2):
                try:
                    self._verbinden()
                    antwoord = self._wissel(pdu, unit)
                    if ruw:
                        return antwoord
                    if antwoord[0] & 0x80:
                        code = antwoord[1] if len(antwoord) > 1 else 0
                        raise ModbusFout(f"Modbus-fout {code:#04x} op functie {pdu[0]}"
                                         + (" (geen toegang of register bestaat niet)" if code == 2 else ""))
                    return antwoord
                except ModbusFout:
                    raise
                except (OSError, ConnectionError, struct.error) as e:
                    self.sluiten()
                    if poging:
                        raise ModbusFout(f"{self.host}:{self.poort} niet bereikbaar: {e}") from None

    def lees(self, adres, aantal):
        a = self._vraag(struct.pack(">BHH", 3, adres, aantal))
        if len(a) < 2 or a[1] != aantal * 2:
            raise ModbusFout(f"onverwacht antwoord bij lezen van {adres}")
        return list(struct.unpack(f">{aantal}H", a[2:2 + aantal * 2]))

    def schrijf(self, adres, waarden):
        if len(waarden) == 1:
            self._vraag(struct.pack(">BHH", 6, adres, waarden[0] & 0xFFFF))
        else:
            self._vraag(struct.pack(f">BHHB{len(waarden)}H", 16, adres, len(waarden), len(waarden) * 2,
                                    *[w & 0xFFFF for w in waarden]))


def _u32(r):
    return (r[0] << 16) | r[1]


def _i32(r):
    v = _u32(r)
    return v - (1 << 32) if v & 0x80000000 else v


def _woorden32(v):
    v = int(v) & 0xFFFFFFFF
    return [v >> 16, v & 0xFFFF]


# Registers van een Huawei SUN2000 met LUNA2000-batterij en DTSU666-meter (zoals huawei-solar-lib ze gebruikt).
REG_PV = 32064                 # I32 W  ingangsvermogen zonnepanelen
REG_AC = 32080                 # I32 W  actief vermogen omvormer
REG_METER = 37113              # I32 W  netmeter, + = injectie
REG_SOC = 37760                # U16 /10 %
REG_BATT = 37765               # I32 W  + = laden
REG_BATT_MAX_LADEN_CAP = 37046     # U32 W  (wat de batterij aankan)
REG_BATT_MAX_ONTLADEN_CAP = 37048  # U32 W
REG_MAX_LADEN = 47075          # U32 W  schrijfbaar
REG_MAX_ONTLADEN = 47077       # U32 W  schrijfbaar
REG_GEDWONGEN_DUUR = 47083     # U16 min
REG_GEDWONGEN_OPDRACHT = 47100  # U16 0 stop, 1 laden, 2 ontladen
REG_GEDWONGEN_DOEL = 47246     # U16 0 = op tijd, 1 = tot SOC
REG_GEDWONGEN_LAAD_W = 47247   # U32
REG_GEDWONGEN_ONTLAAD_W = 47249  # U32
REG_NETLADEN_W = 47242         # U32 W  maximaal laadvermogen van het net
REG_NETLADEN_MAX = 47244       # U32 W
REG_APC = 47415                # U16 actief-vermogenregeling
REG_SOH_KALIBRATIE = 37926     # U16 0 idle, 1 vereist, 2 bezig (batterijcontrole)
REG_APC_W = 47416              # I32
REG_APC_PCT = 47418            # I16

APC_NAMEN = {0: "Unlimited", 1: "DI active scheduling", 5: "Zero power grid connection",
             6: "Power-limited grid connection (W)", 7: "Power-limited grid connection (%)"}


class HuaweiLokaal:
    """Huawei SUN2000 + LUNA2000 rechtstreeks via Modbus TCP (SDongle op poort 502, of de omvormer zelf)."""

    APPARAAT = "huawei_lokaal"
    VOORVOEGSEL = "huawei_lokaal_"
    VERS_S = 3.0          # metingen zo lang hergebruiken
    INSTELLING_VERS_S = 600.0

    # entiteit -> (naam, eenheid)
    ENTITEITEN = {
        "sensor.huawei_lokaal_input_power": ("Zonnepanelen (Huawei lokaal)", "W"),
        "sensor.huawei_lokaal_active_power": ("Omvormer vermogen (Huawei lokaal)", "W"),
        "sensor.huawei_lokaal_power_meter_active_power": ("Netmeter (Huawei lokaal)", "W"),
        "sensor.huawei_lokaal_batteries_state_of_capacity": ("Batterijpercentage (Huawei lokaal)", "%"),
        "sensor.huawei_lokaal_batteries_charge_discharge_power": ("Batterij laden/ontladen (Huawei lokaal)", "W"),
        "sensor.huawei_lokaal_active_power_control_mode": ("Actief vermogen regelmodus (Huawei lokaal)", None),
        "sensor.huawei_lokaal_batteries_soh_calibration_status": ("Batterijcontrole (Huawei lokaal)", None),
        "number.huawei_lokaal_batteries_maximum_charging_power": ("Maximaal laadvermogen (Huawei lokaal)", "W"),
        "number.huawei_lokaal_batteries_maximum_discharging_power": ("Maximaal ontlaadvermogen (Huawei lokaal)", "W"),
        "number.huawei_lokaal_batteries_grid_charge_maximum_power": ("Maximaal laadvermogen van het net (Huawei lokaal)", "W"),
    }
    # Wat Kwartiermeester standaard gebruikt als deze bron ingesteld is
    STANDAARD = {
        "entiteit_net": "sensor.huawei_lokaal_power_meter_active_power",
        "entiteit_batterij": "sensor.huawei_lokaal_batteries_charge_discharge_power",
        "entiteit_batterij_soc": "sensor.huawei_lokaal_batteries_state_of_capacity",
        "entiteit_batterij_max_laden": "number.huawei_lokaal_batteries_maximum_charging_power",
        "entiteit_batterij_max_ontladen": "number.huawei_lokaal_batteries_maximum_discharging_power",
    }
    STANDAARD_PV = "sensor.huawei_lokaal_input_power"

    NUMMERS = {  # entiteit -> (register, register met het maximum)
        "number.huawei_lokaal_batteries_maximum_charging_power": (REG_MAX_LADEN, REG_BATT_MAX_LADEN_CAP),
        "number.huawei_lokaal_batteries_maximum_discharging_power": (REG_MAX_ONTLADEN, REG_BATT_MAX_ONTLADEN_CAP),
        "number.huawei_lokaal_batteries_grid_charge_maximum_power": (REG_NETLADEN_W, REG_NETLADEN_MAX),
    }

    def __init__(self, host, poort=502, unit=1, client=None, gebruiker="installer", wachtwoord=""):
        self.client = client or ModbusTCP(host, poort, unit)
        self.host = host
        self.gebruiker, self.wachtwoord = gebruiker or "installer", wachtwoord or ""
        self.ingelogd = None    # None = niet geprobeerd (geen wachtwoord), True/False
        if self.wachtwoord:
            self.client.na_verbinden = self._inloggen
            threading.Thread(target=self._hartslag, daemon=True).start()
        self.waarden = {}       # entiteit -> waarde (None = niet leesbaar)
        self.maxima = {}        # entiteit -> max
        self.gelezen = 0.0
        self.instellingen_gelezen = 0.0
        self.fout = None
        self.lock = threading.Lock()

    # ---------------------------------------------------------------- inloggen
    @staticmethod
    def _digest(wachtwoord, zaad):
        return hmac.digest(hashlib.sha256(wachtwoord.encode()).digest(), zaad, hashlib.sha256)

    def _inloggen(self, wissel):
        """Huawei-login (functie 0x41), nodig om te schrijven via de wifi van de omvormer. Zoals huawei-solar-lib."""
        a = wissel(bytes([0x41, 0x24, 1, 0]))
        if a[0] & 0x80 or len(a) < 19:
            raise ModbusFout("inloggen: geen uitdaging ontvangen")
        uitdaging = a[3:19]
        eigen = secrets.token_bytes(16)
        naam = self.gebruiker.encode()
        mac = self._digest(self.wachtwoord, uitdaging)
        inhoud = eigen + bytes([len(naam)]) + naam + bytes([len(mac)]) + mac
        a = wissel(bytes([0x41, 0x25, len(inhoud)]) + inhoud)
        if a[0] & 0x80 or len(a) < 5 or a[3]:
            self.ingelogd = False
            log.warning("Huawei: inloggen als %s mislukt (wachtwoord?)", self.gebruiker)
            return
        if a[5:5 + a[4]] != self._digest(self.wachtwoord, eigen):
            self.ingelogd = False
            log.warning("Huawei: antwoord bij inloggen klopt niet – ik vertrouw deze verbinding niet")
            return
        self.ingelogd = True
        log.info("Huawei: ingelogd als %s", self.gebruiker)

    def _hartslag(self):
        """Houdt de login-sessie open (zoals de Huawei Solar-integratie: register 49999 elke 15 s)."""
        while True:
            time.sleep(15)
            if self.ingelogd:
                try:
                    self.client.schrijf(49999, [1])
                except Exception as e:  # noqa: BLE001
                    log.info("Huawei: hartslag mislukt: %s", e)

    # ---------------------------------------------------------------- lezen
    def eigen(self, entiteit):
        return isinstance(entiteit, str) and entiteit.split(".", 1)[-1].startswith(self.VOORVOEGSEL)

    def _blok(self, adres, aantal, fn):
        try:
            return fn(self.client.lees(adres, aantal))
        except ModbusFout as e:
            if "niet bereikbaar" in str(e):
                raise
            return None  # register bestaat niet (bv. geen batterij of meter)

    def _bijwerken(self, forceer=False):
        nu = time.time()
        with self.lock:
            if not forceer and nu - self.gelezen < self.VERS_S:
                return
            w = {}
            try:
                w["sensor.huawei_lokaal_input_power"] = self._blok(REG_PV, 2, _i32)
                w["sensor.huawei_lokaal_active_power"] = self._blok(REG_AC, 2, _i32)
                w["sensor.huawei_lokaal_power_meter_active_power"] = self._blok(REG_METER, 2, _i32)
                w["sensor.huawei_lokaal_batteries_state_of_capacity"] = self._blok(REG_SOC, 1, lambda r: r[0] / 10.0)
                w["sensor.huawei_lokaal_batteries_charge_discharge_power"] = self._blok(REG_BATT, 2, _i32)
                if forceer or nu - self.instellingen_gelezen > 60:
                    # instellingen veranderen zelden: minder vaak lezen
                    for ent, (reg, _m) in self.NUMMERS.items():
                        w[ent] = self._blok(reg, 2, _u32)
                    w["sensor.huawei_lokaal_batteries_soh_calibration_status"] = self._blok(
                        REG_SOH_KALIBRATIE, 1, lambda r: {0: "Idle", 1: "Required", 2: "In progress"}.get(r[0], str(r[0])))
                    w["sensor.huawei_lokaal_active_power_control_mode"] = self._blok(
                        REG_APC, 1, lambda r: APC_NAMEN.get(r[0], f"mode {r[0]}"))
                    self.instellingen_gelezen = nu
                    if not self.maxima or nu - getattr(self, "_max_t", 0) > self.INSTELLING_VERS_S:
                        for ent, (_r, reg_max) in self.NUMMERS.items():
                            self.maxima[ent] = self._blok(reg_max, 2, _u32)
                        self._max_t = nu
                self.waarden.update(w)
                self.fout = None
            except ModbusFout as e:
                self.fout = str(e)
                self.waarden = {}
            self.gelezen = nu

    def toestand(self, entiteit):
        if entiteit not in self.ENTITEITEN:
            raise RuntimeError(f"HTTP 404 Not Found: {entiteit} bestaat niet bij de lokale Huawei-koppeling")
        self._bijwerken()
        naam, eenheid = self.ENTITEITEN[entiteit]
        waarde = self.waarden.get(entiteit)
        attr = {"friendly_name": naam}
        if eenheid:
            attr["unit_of_measurement"] = eenheid
        if entiteit.startswith("number."):
            attr.update({"min": 0, "max": self.maxima.get(entiteit) or 5000, "step": 1})
        return {"entity_id": entiteit, "state": "unavailable" if waarde is None else str(waarde), "attributes": attr}

    def alle_toestanden(self):
        self._bijwerken()
        # alleen entiteiten die het toestel echt heeft (bv. geen batterij = geen batterij-entiteiten)
        return [self.toestand(e) for e in self.ENTITEITEN
                if self.waarden.get(e) is not None or not self.waarden]

    # ---------------------------------------------------------------- sturen
    def eigen_dienst(self, domein, data):
        data = data or {}
        if domein == "huawei_solar":
            return data.get("device_id") == self.APPARAAT
        return domein == "number" and self.eigen(data.get("entity_id"))

    def _schrijf(self, adres, waarden):
        self.client.schrijf(adres, waarden)

    def dienst(self, domein, dienst, data):
        data = data or {}
        if domein == "number" and dienst == "set_value":
            ent = data["entity_id"]
            if ent not in self.NUMMERS:
                raise RuntimeError(f"{ent} is niet instelbaar")
            w = max(int(round(float(data["value"]))), 0)
            maxi = self.maxima.get(ent)
            if maxi:
                w = min(w, maxi)
            self._schrijf(self.NUMMERS[ent][0], _woorden32(w))
            self.waarden[ent] = w
            return []
        if domein != "huawei_solar":
            raise RuntimeError(f"dienst {domein}.{dienst} kan niet lokaal")
        if dienst in ("forcible_charge", "forcible_discharge"):
            duur = int(data.get("duration") or 0)
            if not 1 <= duur <= 1440:
                raise RuntimeError("duur moet tussen 1 en 1440 minuten liggen")
            vermogen = max(int(round(float(data.get("power") or 0))), 0)
            laden = dienst == "forcible_charge"
            self._schrijf(REG_GEDWONGEN_LAAD_W if laden else REG_GEDWONGEN_ONTLAAD_W, _woorden32(vermogen))
            self._schrijf(REG_GEDWONGEN_DUUR, [duur])
            self._schrijf(REG_GEDWONGEN_DOEL, [0])
            self._schrijf(REG_GEDWONGEN_OPDRACHT, [1 if laden else 2])
            return []
        if dienst == "stop_forcible_charge":
            self._schrijf(REG_GEDWONGEN_OPDRACHT, [0])
            self._schrijf(REG_GEDWONGEN_ONTLAAD_W, _woorden32(0))
            self._schrijf(REG_GEDWONGEN_DUUR, [0])
            self._schrijf(REG_GEDWONGEN_DOEL, [0])
            return []
        if dienst in ("set_zero_power_grid_connection", "reset_maximum_feed_grid_power"):
            self._schrijf(REG_APC, [5 if dienst == "set_zero_power_grid_connection" else 0])
            self._schrijf(REG_APC_W, _woorden32(0))
            self._schrijf(REG_APC_PCT, [0])
            self.instellingen_gelezen = 0  # meteen opnieuw inlezen
            return []
        raise RuntimeError(f"huawei_solar.{dienst} wordt lokaal (nog) niet ondersteund")


# Registers van een Alfen Eve (NG9xx/NG910), per laadpunt op unit-id 1 (rechterkant van een Double: 2).
# Alfen's document telt vanaf 1, maar op de draad is het adres gelijk aan het nummer in de tabel
# (zo doen evcc en de Alfen Modbus-integratie van Home Assistant het ook).
ALFEN_STATUS = 1200            # 16 registers: 1201-1205 toestand (tekst), 1206 F32 toegepaste max. stroom,
#                                1208 U32 geldig nog s, 1210 F32 opdracht, 1212 F32 veilige stroom, 1214 U16 overgenomen, 1215 U16 fasen
ALFEN_STROOM = 1210            # F32 A  schrijfbaar
ALFEN_FASEN = 1215             # U16 1 of 3  schrijfbaar
ALFEN_VERMOGEN = 344           # F32 W
ALFEN_SPANNING_STROOM = 306    # 20 registers: 306-311 spanning L-N, 320-325 stroom L1-L3
ALFEN_ENERGIE = 374            # F64 Wh


def _f32(r):
    """FLOAT32; None als de meter die waarde niet kent (NaN)."""
    v = struct.unpack(">f", struct.pack(">HH", r[0], r[1]))[0]
    return v if math.isfinite(v) else None


def _f64(r):
    v = struct.unpack(">d", struct.pack(">HHHH", *r[:4]))[0]
    return v if math.isfinite(v) else None


class AlfenLokaal:
    """Alfen Eve rechtstreeks via Modbus TCP (Active Load Balancing met databron 'energiebeheersysteem').

    De laadpaal onthoudt een opdracht maar even (standaard 60 s) en valt daarna terug op zijn eigen veilige
    stroom. onderhoud() herhaalt ze daarom, en wordt alleen vanuit de regellus opgeroepen: loopt die vast,
    dan stopt het herhalen en neemt de laadpaal zelf zijn veilige stroom."""

    VOORVOEGSEL = "alfen_lokaal_"
    VERS_S = 3.0
    PAUZE_NA_FOUT_S = 30.0    # niet elke stap op een time-out wachten: de piekbewaking moet doorlopen
    HERHAAL_S = 20.0
    MAX_A = 32

    STROOM = "number.alfen_lokaal_laadstroom"
    VERMOGEN = "sensor.alfen_lokaal_laadvermogen"
    STATUS = "sensor.alfen_lokaal_status"
    ENERGIE = "sensor.alfen_lokaal_meterstand"
    FASEN = "select.alfen_lokaal_fasen"
    ENTITEITEN = {
        STROOM: ("Laadstroom (Alfen rechtstreeks)", "A"),
        VERMOGEN: ("Laadvermogen (Alfen rechtstreeks)", "W"),
        STATUS: ("Status (Alfen rechtstreeks)", None),
        ENERGIE: ("Meterstand (Alfen rechtstreeks)", "kWh"),
        FASEN: ("Fasen (Alfen rechtstreeks)", None),
    }
    # Wat er bij Laadpaal → Koppeling komt te staan als deze koppeling in gebruik is
    STANDAARD = {
        "lp_entiteit_stroom": STROOM,
        "lp_entiteit_vermogen": VERMOGEN,
        "lp_entiteit_verbonden": STATUS,
        "lp_entiteit_schakelaar": "",        # 0 A = niet laden
        "lp_entiteit_veilige_stroom": "",    # via Modbus alleen leesbaar
        "lp_entiteit_fasen": "",             # fasen wisselen kies je bewust zelf
    }

    def __init__(self, host, poort=502, unit=1, client=None):
        self.client = client or ModbusTCP(host, poort, unit, timeout=3.0, wacht_na_verbinden=0)
        self.host = host
        self.waarden = {}
        self.fout = None
        self.gelezen = 0.0
        self.energie_gelezen = 0.0
        self.geschreven = 0.0
        self.opdracht_a = None      # laatst gestuurde stroom
        self.opdracht_sinds = 0.0
        self.toegepast_a = self.veilig_a = self.geldig_s = self.overgenomen = None
        self.code = None            # IEC 61851-toestand: A, B1, C2, …
        self._auto_gezien = 0.0
        self.lock = threading.RLock()

    # ---------------------------------------------------------------- lezen
    def eigen(self, entiteit):
        return isinstance(entiteit, str) and entiteit.split(".", 1)[-1].startswith(self.VOORVOEGSEL)

    def _status_tekst(self, code, nu):
        letter = code[0]
        if letter in "BCD":
            self._auto_gezien = nu
            return "Charging" if letter in "CD" and code[1:2] == "2" else "Connected"
        if letter == "A":
            self._auto_gezien = 0.0
            return "Available"
        # E en F: laadpunt niet beschikbaar. Alfen meldt E ook enkele seconden aan het einde van een laadbeurt,
        # terwijl de auto er nog aan hangt: dat mag de laadsessie niet afsluiten.
        if nu - self._auto_gezien < 60:
            return "Connected"
        return f"Not available ({letter})"

    def _vermogen(self):
        w = _f32(self.client.lees(ALFEN_VERMOGEN, 2))
        if w is not None:
            return round(w, 1)
        # Sommige meters geven geen totaal: optellen per fase
        r = self.client.lees(ALFEN_SPANNING_STROOM, 20)
        delen = [(_f32(r[2 * i:]), _f32(r[14 + 2 * i:])) for i in range(3)]
        delen = [v * a for v, a in delen if v is not None and a is not None]
        return round(sum(delen), 1) if delen else None

    def _bijwerken(self, forceer=False):
        nu = time.time()
        with self.lock:
            if not forceer and nu - self.gelezen < (self.PAUZE_NA_FOUT_S if self.fout else self.VERS_S):
                return
            try:
                r = self.client.lees(ALFEN_STATUS, 16)
                code = struct.pack(">5H", *r[1:6]).split(b"\0")[0].decode("ascii", "replace").strip().upper()
                if code[:1] not in tuple("ABCDEF"):
                    raise ModbusFout(f"{self.host} antwoordt niet zoals een Alfen-laadpaal (toestand {code!r})")
                w = {self.STATUS: self._status_tekst(code, nu), self.VERMOGEN: self._vermogen()}
                self.code = code
                self.toegepast_a, self.geldig_s = _f32(r[6:]), _u32(r[8:])
                w[self.STROOM] = _f32(r[10:])
                self.veilig_a, self.overgenomen = _f32(r[12:]), r[14] == 1
                w[self.FASEN] = str(r[15]) if r[15] in (1, 3) else None
                if nu - self.energie_gelezen >= 60:
                    wh = _f64(self.client.lees(ALFEN_ENERGIE, 4))
                    w[self.ENERGIE] = None if wh is None else round(wh / 1000, 3)
                    self.energie_gelezen = nu
                self.waarden.update(w)
                self.fout = None
            except ModbusFout as e:
                if not self.fout:
                    log.warning("Alfen rechtstreeks: %s", e)
                self.fout = str(e)
                self.waarden = {}
                self.energie_gelezen = 0.0
            self.gelezen = time.time()

    def toestand(self, entiteit):
        if entiteit not in self.ENTITEITEN:
            raise RuntimeError(f"HTTP 404 Not Found: {entiteit} bestaat niet bij de rechtstreekse Alfen-koppeling")
        self._bijwerken()
        if self.fout:
            raise RuntimeError(self.fout)
        return self._als_entiteit(entiteit)

    def _als_entiteit(self, entiteit):
        naam, eenheid = self.ENTITEITEN[entiteit]
        waarde = self.waarden.get(entiteit)
        attr = {"friendly_name": naam}
        if eenheid:
            attr["unit_of_measurement"] = eenheid
        if entiteit == self.STROOM:
            attr.update({"min": 0, "max": self.MAX_A, "step": 1})
        elif entiteit == self.FASEN:
            attr["options"] = ["1", "3"]
        return {"entity_id": entiteit, "state": "unavailable" if waarde is None else str(waarde), "attributes": attr}

    def alle_toestanden(self):
        self._bijwerken()
        # Niet bereikbaar: alles als 'unavailable' tonen, zodat het geen verdwenen sensoren lijken
        return [self._als_entiteit(e) for e in self.ENTITEITEN if self.waarden.get(e) is not None or not self.waarden]

    # ---------------------------------------------------------------- sturen
    def eigen_dienst(self, domein, data):
        return domein in ("number", "select") and self.eigen((data or {}).get("entity_id"))

    def _controleer(self):
        """Nooit schrijven naar iets dat zich niet als een Alfen gedraagt of net niet bereikbaar was."""
        self._bijwerken()
        if self.fout:
            raise RuntimeError(self.fout)

    def _stroom_schrijven(self, a):
        self.client.schrijf(ALFEN_STROOM, list(struct.unpack(">HH", struct.pack(">f", a))))
        if a != self.opdracht_a:
            self.opdracht_sinds = time.time()
        self.opdracht_a = a
        self.geschreven = time.time()
        self.waarden[self.STROOM] = a

    def dienst(self, domein, dienst, data):
        ent = data["entity_id"]
        with self.lock:
            self._controleer()
            if ent == self.STROOM and dienst == "set_value":
                a = float(data["value"])
                if not math.isfinite(a):
                    raise RuntimeError("ongeldige laadstroom")
                self._stroom_schrijven(min(max(a, 0.0), float(self.MAX_A)))
                return []
            if ent == self.FASEN and dienst == "select_option":
                if str(data["option"]) not in ("1", "3"):
                    raise RuntimeError("fasen moet 1 of 3 zijn")
                self.client.schrijf(ALFEN_FASEN, [int(data["option"])])
                self.waarden[self.FASEN] = str(data["option"])
                return []
        raise RuntimeError(f"{domein}.{dienst} op {ent} kan niet bij de rechtstreekse Alfen-koppeling")

    def onderhoud(self, stroom_a):
        """Opdracht herhalen voor ze vervalt (ook 0 A, anders begint de laadpaal zelf te laden)."""
        if stroom_a is None or (stroom_a == self.opdracht_a and time.time() - self.geschreven < self.HERHAAL_S):
            return
        self.dienst("number", "set_value", {"entity_id": self.STROOM, "value": stroom_a})

    def probleem(self):
        """Uitleg als de laadpaal wel antwoordt maar onze opdracht niet (volledig) uitvoert."""
        if self.fout or not self.opdracht_a or time.time() - self.opdracht_sinds < 30 or self.gelezen < self.geschreven:
            return None
        if self.overgenomen is False:
            return ("de laadpaal negeert de laadstroom – zet in de laadpaal Active Load Balancing aan met "
                    "databron 'Energy Management System' en modus 'Socket'")
        if self.code and self.code[0] in "BCD" and self.toegepast_a is not None \
                and self.toegepast_a < self.opdracht_a - 0.5:
            return (f"gevraagd {self.opdracht_a:.0f} A, maar de laadpaal laat zelf maar {self.toegepast_a:.0f} A toe "
                    "(een maximumstroom in de laadpaal of in de Alfen-integratie)")
        return None


class ModbusProxy:
    """Doorgeefluik: andere Modbus-klanten (bv. de Huawei Solar-integratie in Home Assistant) verbinden met
    Kwartiermeester, en Kwartiermeester geeft hun vragen door over zijn ene verbinding met de omvormer.
    Nodig omdat de wifi van een Huawei-omvormer maar één verbinding tegelijk aanvaardt."""

    def __init__(self, client, poort=502, adres="0.0.0.0"):
        self.client = client
        self.poort = int(poort)
        self.klanten = set()
        self.fout = None
        self.vragen = 0
        proxy = self

        class Behandelaar(socketserver.BaseRequestHandler):
            def handle(self):
                sock = self.request
                sock.settimeout(300)
                gen = None
                proxy.klanten.add(self.client_address[0])
                try:
                    while True:
                        kop = b""
                        while len(kop) < 7:
                            stuk = sock.recv(7 - len(kop))
                            if not stuk:
                                return
                            kop += stuk
                        tid, proto, lengte, unit = struct.unpack(">HHHB", kop)
                        pdu = b""
                        while len(pdu) < lengte - 1:
                            stuk = sock.recv(lengte - 1 - len(pdu))
                            if not stuk:
                                return
                            pdu += stuk
                        try:
                            antwoord = proxy.client.ruw(pdu, unit)
                        except ModbusFout:
                            antwoord = bytes([pdu[0] | 0x80, 0x0B])  # gateway: doel antwoordt niet
                        # Nieuwe verbinding met de omvormer sinds deze klant begon? Dan is zijn login weg:
                        # verbinding sluiten zodat hij opnieuw verbindt en inlogt.
                        if gen is None:
                            gen = proxy.client.generatie
                        elif proxy.client.generatie != gen:
                            log.info("Proxy: verbinding met de omvormer vernieuwd – %s moet opnieuw verbinden",
                                     self.client_address[0])
                            return
                        proxy.vragen += 1
                        sock.sendall(struct.pack(">HHHB", tid, proto, len(antwoord) + 1, unit) + antwoord)
                except (OSError, struct.error):
                    return
                finally:
                    proxy.klanten.discard(self.client_address[0])

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        try:
            self.server = Server((adres, self.poort), Behandelaar)
        except OSError as e:
            self.server = None
            self.fout = f"poort {self.poort} niet beschikbaar: {e}"
            log.warning("Huawei-proxy: %s", self.fout)
            return
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        log.info("Huawei-proxy luistert op poort %d", self.poort)
